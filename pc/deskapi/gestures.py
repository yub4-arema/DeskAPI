from .models import Gesture, Prediction, TapEvent


class GestureFSM:
    def __init__(self, tap_gap_ms=400, actions=()):
        self.gap = tap_gap_ms / 1000
        self.delayed = {a["when"]["region"] for a in actions if a["when"]["taps"] >= 2}
        self.region: str | None = None
        self.count = 0
        self.last_at = 0.

    @property
    def deadline(self):
        return self.last_at + self.gap if self.region is not None else None

    def _finish(self):
        if self.region is None:
            return []
        result = [Gesture(self.region, self.count, self.last_at)]
        self.region, self.count = None, 0
        return result

    def flush(self, now: float):
        return self._finish() if self.deadline is not None and now > self.deadline else []

    def add(self, prediction: Prediction, tap: TapEvent):
        result = self.flush(tap.received_at)
        if prediction.region == "unknown":
            # An unrecognized physical tap breaks the sequence; never join across it.
            return result + self._finish()
        if self.region is not None and prediction.region != self.region:
            result += self._finish()
        self.region = prediction.region
        self.count += 1
        self.last_at = tap.received_at
        if self.region not in self.delayed:
            result += self._finish()
        return result
