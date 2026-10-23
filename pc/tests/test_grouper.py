import asyncio
from contextlib import aclosing
from time import monotonic

import pytest

from deskapi.grouper import Grouper, SequenceStats, grouped_readings
from deskapi.models import SensorReading


def reading(sensor=0, at=1., seq=0):
    return SensorReading(sensor, seq, 100, 100 + sensor, 200 + sensor, at)


def test_window_boundary_and_zero_fill():
    grouper = Grouper(40)
    assert grouper.add(reading()) == []
    assert grouper.add(reading(2, 1.039)) == []
    assert grouper.flush(1.039999) == []
    [tap] = grouper.add(reading(1, 1.040))
    assert tap.peaks == (100, 0, 102, 0)
    assert tap.energies == (200, 0, 202, 0)
    assert tap.present == (True, False, True, False)
    assert tap.received_at == 1.
    [second] = grouper.flush(2)
    assert second.peaks == (0, 101, 0, 0)
    assert grouper.flush(3) == []


def test_all_four_still_wait_until_window_ends_and_ignore_duplicate():
    grouper = Grouper()
    for i in range(4):
        assert not grouper.add(reading(i, 1 + i * .001))
    grouper.add(SensorReading(0, 1, 0, 999, 999, 1.01))
    assert grouper.flush(1.04)[0].peaks == (100, 101, 102, 103)


def test_sequence_wrap_duplicates_reordering_reset_and_gaps():
    stats = SequenceStats()
    for seq in (65534, 65535, 0, 3):
        assert stats.observe(reading(seq=seq))
    assert not stats.observe(reading(seq=3))
    assert not stats.observe(reading(seq=2))
    assert stats.snapshot() == dict(received=4, missing=2, loss_rate=2/6, duplicates=1, out_of_order=1)
    stats.reset(0)
    assert stats.observe(reading(seq=0))
    assert stats.missing == 2


async def test_flush_during_silence_and_close_source():
    closed = asyncio.Event()

    class Source:
        kind = "sim"

        async def readings(self):
            try:
                yield reading(at=monotonic())
                await asyncio.Event().wait()
            finally:
                closed.set()

    async with aclosing(grouped_readings(Source(), 10)) as stream:
        tap = await asyncio.wait_for(anext(stream), 1)
        assert tap.peaks == (100, 0, 0, 0)
    assert closed.is_set()


async def test_finite_source_flush_and_exception_propagation():
    class Source:
        kind = "sim"

        async def readings(self):
            yield reading(at=monotonic())

    assert len([tap async for tap in grouped_readings(Source())]) == 1

    class Broken:
        kind = "serial"

        async def readings(self):
            raise RuntimeError("source error")
            yield

    with pytest.raises(RuntimeError, match="source error"):
        _ = [tap async for tap in grouped_readings(Broken())]
