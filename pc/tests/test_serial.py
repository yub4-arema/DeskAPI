import asyncio
import time

import pytest

from deskapi.models import SensorReading
from deskapi.grouper import SequenceStats
from deskapi.sources import serial as module
from deskapi.sources.serial import Hello, SerialSource, parse_line, scan_ports


@pytest.mark.parametrize("line", ["", "boot log", "S,2048", "HELLO,4", "HELLO,x", "T,0,1,2,3", "T,0,1,2,-1,5", "T,0,65536,1,2,3", "T,0,1,-1,2,3", "T,0,1,2,3,65536"])
def test_malformed_and_debug_lines(line):
    assert parse_line(line) is None


def test_valid_lines_and_pc_timestamp():
    assert parse_line("HELLO,2\r\n") == Hello(2)
    assert parse_line("T,3,65535,4294967295,4095,65535\n", 10) == SensorReading(3, 65535, 4294967295, 4095, 65535, 10)


def test_scan_mapping_and_duplicate_ids(monkeypatch):
    monkeypatch.setattr(module, "_probe", lambda port, timeout: (port, int(port[-1])))
    assert scan_ports(["COM0", "COM1"]) == {"COM0": 0, "COM1": 1}
    monkeypatch.setattr(module, "_probe", lambda port, timeout: (port, 0))
    with pytest.raises(ValueError, match="duplicate"):
        scan_ports(["COM0", "COM1"])


async def test_serial_hello_gate_thread_shutdown_and_reboot(monkeypatch):
    connections = []
    monkeypatch.setattr(module, "scan_ports", lambda ports: {"COM0": 0})

    class Connection:
        def __init__(self, *args, **kwargs):
            self.lines = iter([b"T,0,100,100,1,1\n", b"HELLO,0\n", b"T,0,10,100,50,500\n"])
            self.closed = False
            connections.append(self)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.closed = True

        def readline(self):
            time.sleep(.002)
            return next(self.lines, b"")

    monkeypatch.setattr(module.serial, "Serial", Connection)
    stats = SequenceStats()
    stats.last[0] = 200
    source = SerialSource(["COM0"], stats)
    stream = source.readings()
    item = await asyncio.wait_for(anext(stream), 2)
    assert item.seq == 10
    assert stats.last == {}
    assert source.status[0] == "connected"
    await stream.aclose()
    assert all(c.closed for c in connections)
    assert source.status[0] == "disconnected"
