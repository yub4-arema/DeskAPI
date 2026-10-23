from dataclasses import dataclass, field
import math
import os
from pathlib import Path
import re

from dotenv import load_dotenv
import yaml

from .models import REGIONS

ROOT = Path(__file__).resolve().parents[2]


@dataclass
class Config:
    source_type: str = "serial"
    ports: str | list[str] = "auto"
    group_window_ms: float = 40
    tap_gap_ms: float = 400
    min_confidence: float = 0.6
    samples: Path = field(default_factory=lambda: ROOT / "data/samples.csv")
    model: Path = field(default_factory=lambda: ROOT / "data/model.joblib")
    actions: list[dict] = field(default_factory=list)


def expand_env(value):
    if isinstance(value, str):
        return re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}",
                      lambda m: os.environ.get(m[1], m[0]), value)
    if isinstance(value, dict):
        return {k: expand_env(v) for k, v in value.items()}
    if isinstance(value, list):
        return [expand_env(v) for v in value]
    return value


def load_config(path: Path | None = None) -> Config:
    path = path.resolve() if path else ROOT / "config.yaml"
    load_dotenv(path.parent / ".env", override=False)
    if not path.exists():
        if path != ROOT / "config.yaml":
            raise ValueError(f"Config not found: {path}")
        path = ROOT / "config.example.yaml"
    raw = expand_env(yaml.safe_load(path.read_text(encoding="utf-8")) or {})
    source, gesture, data = (raw.get(k, {}) for k in ("source", "gesture", "data"))
    config = Config(
        source_type=source.get("type", "serial"), ports=source.get("ports", "auto"),
        group_window_ms=float(gesture.get("group_window_ms", 40)),
        tap_gap_ms=float(gesture.get("tap_gap_ms", 400)),
        min_confidence=float(gesture.get("min_confidence", .6)),
        samples=(path.parent / data.get("samples", "data/samples.csv")).resolve(),
        model=(path.parent / data.get("model", "data/model.joblib")).resolve(),
        actions=raw.get("actions", []),
    )
    if config.source_type not in ("serial", "sim"):
        raise ValueError("source must be serial or sim (BLE is Phase 2)")
    if config.ports != "auto" and (not isinstance(config.ports, list) or
                                   not all(isinstance(p, str) for p in config.ports)):
        raise ValueError("ports must be auto or a list of port names")
    if not all(math.isfinite(v) and v > 0 for v in
               (config.group_window_ms, config.tap_gap_ms)):
        raise ValueError("windows must be positive finite numbers")
    if config.group_window_ms >= config.tap_gap_ms:
        raise ValueError("group_window_ms must be less than tap_gap_ms")
    if not 0 <= config.min_confidence <= 1:
        raise ValueError("min_confidence must be 0..1")
    seen = set()
    for action in config.actions:
        when = action.get("when", {})
        key = (when.get("region"), when.get("taps"))
        if key[0] not in REGIONS or type(key[1]) is not int or key[1] < 1:
            raise ValueError(f"invalid action binding: {key}")
        if key in seen:
            raise ValueError(f"duplicate action binding: {key}")
        seen.add(key)
        if action.get("type") not in ("slack_webhook", "github_dispatch", "webhook"):
            raise ValueError("unsupported action type")
    return config
