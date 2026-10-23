from typing import AsyncIterator, Protocol

from ..models import SensorReading


class Source(Protocol):
    def readings(self) -> AsyncIterator[SensorReading]: ...
