from dataclasses import dataclass, field
from time import monotonic

REGIONS = ("top_left", "top_right", "bottom_left", "bottom_right")


@dataclass(frozen=True)
class SensorReading:
    sensor_id: int
    seq: int
    t_local_ms: int
    peak: int
    energy: int
    received_at: float = field(default_factory=monotonic)

    def __post_init__(self):
        if not 0 <= self.sensor_id < 4:
            raise ValueError("sensor_id must be 0..3")
        if not 0 <= self.seq <= 65535 or not 0 <= self.t_local_ms <= 0xFFFFFFFF:
            raise ValueError("invalid sequence or local timestamp")
        if not 0 <= self.peak <= 65535 or not 0 <= self.energy <= 65535:
            raise ValueError("peak and energy must be uint16")


@dataclass(frozen=True)
class TapEvent:
    peaks: tuple[int, int, int, int]
    energies: tuple[int, int, int, int]
    received_at: float
    source: str
    present: tuple[bool, bool, bool, bool] = (True, True, True, True)


@dataclass(frozen=True)
class Gesture:
    region: str
    count: int
    received_at: float


@dataclass(frozen=True)
class Prediction:
    region: str
    confidence: float
