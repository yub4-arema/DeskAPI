import numpy as np
import pytest

from deskapi.classifier import RegionClassifier, append_samples, features, read_samples, train
from deskapi.models import REGIONS, TapEvent
from deskapi.sources.sim import sample_tap


@pytest.fixture(scope="module")
def samples():
    rng = np.random.default_rng(42)
    return [(r, sample_tap(r, rng)) for r in REGIONS for _ in range(100)]


@pytest.mark.parametrize("algorithm", ["knn", "logistic"])
def test_cv_and_independent_holdout_accuracy(samples, algorithm, tmp_path):
    classifier, report = train(samples, algorithm)
    assert report.accuracy >= .95
    assert report.matrix.shape == (4, 4)
    assert report.sources == ["sim"]
    rng = np.random.default_rng(291)
    held_out = [(r, sample_tap(r, rng)) for r in REGIONS for _ in range(100)]
    assert sum(classifier.predict(tap).region == region for region, tap in held_out) / 400 >= .95
    path = tmp_path / "model.joblib"
    classifier.save(path)
    loaded = RegionClassifier.load(path)
    assert loaded.predict(held_out[0][1]) == classifier.predict(held_out[0][1])
    assert loaded.metadata["algorithm"] == algorithm


def test_csv_round_trip_and_source_metadata(samples, tmp_path):
    path = tmp_path / "samples.csv"
    append_samples(path, samples[:1])
    append_samples(path, samples[1:])
    restored = read_samples(path)
    assert len(restored) == len(samples)
    assert restored[0][1].peaks == samples[0][1].peaks
    assert restored[0][1].source == "sim"
    with pytest.raises(ValueError, match="at least 5"):
        train(restored[:5])


def test_features_and_unknown_for_silence_or_low_confidence():
    silent = TapEvent((0,)*4, (0,)*4, 0, "sim")
    assert np.isfinite(features(silent)).all()
    assert features(silent).shape == (16,)
    assert RegionClassifier().predict(silent).region == "unknown"

    class Ambiguous:
        classes_ = np.array(REGIONS)

        def predict_proba(self, values):
            return np.array([[.4, .3, .2, .1]])

    classifier = RegionClassifier(Ambiguous(), .6)
    assert classifier.predict(TapEvent((10,)*4, (10,)*4, 0, "sim")).region == "unknown"
    classifier.min_confidence = .4
    assert classifier.predict(TapEvent((10,)*4, (10,)*4, 0, "sim")).region == "top_left"
