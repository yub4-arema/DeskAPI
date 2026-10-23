import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import threading
from time import monotonic

import serial
from serial.tools import list_ports

from ..models import SensorReading


@dataclass(frozen=True)
class Hello:
    sensor_id: int


def parse_line(line: str, received_at: float | None = None) -> Hello | SensorReading | None:
    """Ignore boot/debug/partial lines; never interpret sensor-local time as PC time."""
    parts = line.strip().split(",")
    try:
        if len(parts) == 2 and parts[0] == "HELLO":
            sensor_id = int(parts[1])
            return Hello(sensor_id) if 0 <= sensor_id < 4 else None
        if len(parts) == 6 and parts[0] == "T":
            values = [int(v) for v in parts[1:]]
            return SensorReading(*values, received_at=monotonic() if received_at is None else received_at)
    except ValueError:
        pass
    return None


def _probe(port: str, timeout: float):
    try:
        with serial.Serial(port, 115200, timeout=.2) as connection:
            deadline = monotonic() + timeout
            while monotonic() < deadline:
                item = parse_line(connection.readline().decode("ascii", errors="replace"))
                if isinstance(item, Hello):
                    return port, item.sensor_id
    except (serial.SerialException, OSError):
        pass
    return None


def scan_ports(ports="auto", timeout=3.):
    names = [p.device for p in list_ports.comports()] if ports == "auto" else ports
    if not names:
        return {}
    with ThreadPoolExecutor(max_workers=len(names)) as pool:
        found = list(pool.map(lambda p: _probe(p, timeout), names))
    result = {}
    for entry in found:
        if entry:
            port, sensor_id = entry
            if sensor_id in result.values():
                raise ValueError(f"duplicate SENSOR_ID {sensor_id}: check firmware IDs")
            result[port] = sensor_id
    return result


class SerialSource:
    kind = "serial"

    def __init__(self, ports="auto", stats=None):
        self.ports = ports
        self.stats = stats
        self.status = {i: "disconnected" for i in range(4)}
        self.queue_drops = 0

    async def readings(self):
        mapping = await asyncio.to_thread(scan_ports, self.ports)
        if not mapping:
            raise RuntimeError("No DeskTap sensors found. Check USB/HELLO or use --source sim.")
        loop = asyncio.get_running_loop()
        queue = asyncio.Queue(maxsize=4096)
        stop = threading.Event()

        def deliver(item):
            try:
                queue.put_nowait(item)
            except asyncio.QueueFull:
                self.queue_drops += 1

        def worker(port, expected):
            while not stop.is_set():
                try:
                    with serial.Serial(port, 115200, timeout=.2) as connection:
                        identified = False
                        last_hello = monotonic()
                        previous_local = None
                        while not stop.is_set():
                            item = parse_line(connection.readline().decode("ascii", errors="replace"))
                            if isinstance(item, Hello):
                                if item.sensor_id != expected:
                                    raise serial.SerialException("SENSOR_ID changed")
                                if not identified and self.stats:
                                    loop.call_soon_threadsafe(self.stats.reset, expected)
                                identified = True
                                last_hello = monotonic()
                                loop.call_soon_threadsafe(self.status.__setitem__, expected, "connected")
                            elif isinstance(item, SensorReading) and identified:
                                if item.sensor_id == expected:
                                    # Reboots reset local time/seq; uint32 timestamp wrap is legitimate.
                                    if previous_local is not None and item.t_local_ms < previous_local and previous_local - item.t_local_ms < 0x80000000:
                                        if self.stats:
                                            loop.call_soon_threadsafe(self.stats.reset, expected)
                                    previous_local = item.t_local_ms
                                    loop.call_soon_threadsafe(deliver, item)
                            if monotonic() - last_hello > 6:
                                raise serial.SerialException("HELLO heartbeat timed out")
                except (serial.SerialException, OSError):
                    loop.call_soon_threadsafe(self.status.__setitem__, expected, "disconnected")
                    stop.wait(1.)

        threads = [threading.Thread(target=worker, args=entry, daemon=True) for entry in mapping.items()]
        for thread in threads:
            thread.start()
        try:
            while True:
                yield await queue.get()
        finally:
            stop.set()
            for thread in threads:
                await asyncio.to_thread(thread.join, 2.)
            self.status.update({i: "disconnected" for i in range(4)})
