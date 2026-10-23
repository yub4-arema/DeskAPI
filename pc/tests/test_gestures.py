import pytest

from deskapi.gestures import GestureFSM
from deskapi.models import Prediction, TapEvent


def binding(region="top_left", count=2):
    return {"when": {"region": region, "taps": count}}


def tap(fsm, at, region="top_left"):
    return fsm.add(Prediction(region, 1.), TapEvent((1, 2, 3, 4), (1, 2, 3, 4), at, "sim"))


@pytest.mark.parametrize("count", [1, 2, 3])
def test_counts_and_silence(count):
    fsm = GestureFSM(actions=[binding(count=3)])
    for i in range(count):
        assert tap(fsm, 1 + i * .2) == []
    assert fsm.flush(1 + (count-1)*.2 + .399) == []
    [gesture] = fsm.flush(2 + count)
    assert (gesture.region, gesture.count) == ("top_left", count)
    assert fsm.flush(9) == []


def test_region_interrupt_and_immediate_single():
    fsm = GestureFSM(actions=[binding()])
    assert tap(fsm, 1) == []
    gestures = tap(fsm, 1.2, "top_right")
    assert [(g.region, g.count) for g in gestures] == [("top_left", 1), ("top_right", 1)]
    assert fsm.deadline is None


def test_gap_inclusive_and_late_tap_starts_new_gesture():
    fsm = GestureFSM(tap_gap_ms=400, actions=[binding()])
    tap(fsm, 0)
    assert tap(fsm, .4) == []
    assert fsm.count == 2
    [gesture] = tap(fsm, .801)
    assert gesture.count == 2
    assert fsm.count == 1


def test_unknown_never_counts_or_joins_across_unknown():
    fsm = GestureFSM(actions=[binding()])
    assert not tap(fsm, 0, "unknown")
    tap(fsm, 1)
    assert tap(fsm, 1.1, "unknown")[0].count == 1
    tap(fsm, 1.2)
    assert fsm.flush(2)[0].count == 1
