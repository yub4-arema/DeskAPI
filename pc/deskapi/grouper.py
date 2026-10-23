import asyncio
from contextlib import aclosing, suppress
from typing import AsyncIterator

from .models import SensorReading, TapEvent


class SequenceStats:
    def __init__(self):
        self.last: dict[int, int] = {}
        self.received = self.missing = self.duplicates = self.out_of_order = 0

    def reset(self, sensor_id: int):
        self.last.pop(sensor_id, None)

    def observe(self, reading: SensorReading) -> bool:
        previous = self.last.get(reading.sensor_id)
        if previous is not None:
            delta = (reading.seq - previous) % 65536
            if delta == 0:
                self.duplicates += 1
                return False
            if delta > 32768:
                self.out_of_order += 1
                return False
            self.missing += delta - 1
        self.last[reading.sensor_id] = reading.seq
        self.received += 1
        return True

    def snapshot(self):
        total = self.received + self.missing
        return dict(received=self.received, missing=self.missing,
                    loss_rate=self.missing / total if total else 0,
                    duplicates=self.duplicates, out_of_order=self.out_of_order)


class Grouper:
    def __init__(self, window_ms: float = 40, source: str = "serial"):
        self.window = window_ms / 1000
        self.source = source
        self.pending: dict[int, SensorReading] = {}
        self.started: float | None = None

    @property
    def deadline(self):
        return None if self.started is None else self.started + self.window

    def add(self, reading: SensorReading) -> list[TapEvent]:
        result = self.flush(reading.received_at)
        if self.started is None:
            self.started = reading.received_at
        # A repeated sensor within the same window cannot form another tap.
        self.pending.setdefault(reading.sensor_id, reading)
        return result

    def flush(self, now: float, force: bool = False) -> list[TapEvent]:
        if self.started is None or (not force and now < self.deadline):
            return []
        peaks = tuple(self.pending[i].peak if i in self.pending else 0 for i in range(4))
        energies = tuple(self.pending[i].energy if i in self.pending else 0 for i in range(4))
        event = TapEvent(peaks, energies, self.started, self.source,
                         tuple(i in self.pending for i in range(4)))
        self.pending = {}
        self.started = None
        return [event]


async def grouped_readings(source, window_ms=40, stats=None) -> AsyncIterator[TapEvent]:
    """Flush even when no next reading arrives; propagate producer failures."""
    grouper = Grouper(window_ms, source.kind)
    queue = asyncio.Queue(maxsize=1024)

    async def pump():
        try:
            async with aclosing(source.readings()) as stream:
                async for reading in stream:
                    await queue.put(reading)
        except Exception as exc:
            await queue.put(exc)
        else:
            await queue.put(None)

    producer = asyncio.create_task(pump())
    try:
        while True:
            deadline = grouper.deadline
            timeout = None if deadline is None else max(0, deadline - asyncio.get_running_loop().time())
            try:
                if not queue.empty():
                    item = queue.get_nowait()
                else:
                    item = await asyncio.wait_for(queue.get(), timeout) if timeout is not None else await queue.get()
            except TimeoutError:
                for tap in grouper.flush(asyncio.get_running_loop().time()):
                    yield tap
                continue
            if isinstance(item, Exception):
                raise item
            if item is None:
                for tap in grouper.flush(0, force=True):
                    yield tap
                break
            if stats is not None and not stats.observe(item):
                continue
            for tap in grouper.add(item):
                yield tap
    finally:
        producer.cancel()
        with suppress(asyncio.CancelledError):
            await producer
