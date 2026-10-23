import csv
from dataclasses import dataclass
from pathlib import Path

import joblib
import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import confusion_matrix
from sklearn.model_selection import StratifiedKFold, cross_val_predict
from sklearn.neighbors import KNeighborsClassifier
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from .models import Prediction, REGIONS, TapEvent

COLUMNS = ["region", "source"] + [f"peak_{i}" for i in range(4)] + [f"energy_{i}" for i in range(4)]


def features(tap: TapEvent):
    peaks, energies = np.asarray(tap.peaks, dtype=float), np.asarray(tap.energies, dtype=float)
    return np.concatenate((np.log1p(peaks), np.log1p(energies),
                           peaks / max(peaks.sum(), 1), energies / max(energies.sum(), 1)))


def append_samples(path: Path, samples):
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists() or path.stat().st_size == 0
    with path.open("a", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        if new:
            writer.writerow(COLUMNS)
        for region, tap in samples:
            if region not in REGIONS:
                raise ValueError(f"unknown region: {region}")
            writer.writerow([region, tap.source, *tap.peaks, *tap.energies])


def read_samples(path: Path):
    samples = []
    with path.open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames != COLUMNS:
            raise ValueError("invalid samples CSV header")
        for row in reader:
            if row["region"] not in REGIONS or row["source"] not in ("serial", "sim", "ble"):
                raise ValueError("invalid sample region/source")
            values = [int(row[c]) for c in COLUMNS[2:]]
            if any(not 0 <= v <= 65535 for v in values):
                raise ValueError("sample values must be uint16")
            tap = TapEvent(tuple(values[:4]), tuple(values[4:]), 0., row["source"])
            samples.append((row["region"], tap))
    return samples


@dataclass
class TrainingReport:
    accuracy: float
    matrix: np.ndarray
    samples: int
    sources: list[str]


class RegionClassifier:
    def __init__(self, model=None, min_confidence=.6, metadata=None):
        self.model = model
        self.min_confidence = min_confidence
        self.metadata = metadata or {}

    def predict(self, tap: TapEvent) -> Prediction:
        if not any(tap.peaks) or self.model is None:
            return Prediction("unknown", 0.)
        probabilities = self.model.predict_proba([features(tap)])[0]
        index = int(np.argmax(probabilities))
        confidence = float(probabilities[index])
        region = str(self.model.classes_[index]) if confidence >= self.min_confidence else "unknown"
        return Prediction(region, confidence)

    def save(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        joblib.dump({"version": 1, "model": self.model, "metadata": self.metadata}, path)

    @classmethod
    def load(cls, path: Path, min_confidence=.6):
        # joblib is pickle-based: load only models you trained or trust.
        saved = joblib.load(path)
        if saved.get("version") != 1:
            raise ValueError("unsupported model version")
        return cls(saved["model"], min_confidence, saved["metadata"])


def train(samples, algorithm="knn", min_confidence=.6):
    labels = [region for region, _ in samples]
    if any(labels.count(region) < 5 for region in REGIONS):
        raise ValueError("5-fold CV requires at least 5 samples in each of the four regions")
    if algorithm not in ("knn", "logistic"):
        raise ValueError("algorithm must be knn or logistic")
    # Exact Euclidean KNN, with a tree backend to avoid per-tap OpenMP startup
    # overhead on small 16-dimensional calibration datasets.
    estimator = KNeighborsClassifier(n_neighbors=5, algorithm="ball_tree") if algorithm == "knn" else LogisticRegression(max_iter=2000)
    model = make_pipeline(StandardScaler(), estimator)
    x = np.asarray([features(tap) for _, tap in samples])
    y = np.asarray(labels)
    cv = StratifiedKFold(n_splits=5, shuffle=True, random_state=42)
    predicted = cross_val_predict(model, x, y, cv=cv)
    accuracy = float(np.mean(predicted == y))
    sources = sorted({tap.source for _, tap in samples})
    model.fit(x, y)
    classifier = RegionClassifier(model, min_confidence,
                                  dict(sources=sources, algorithm=algorithm, samples=len(samples), cv_accuracy=accuracy))
    return classifier, TrainingReport(accuracy, confusion_matrix(y, predicted, labels=list(REGIONS)), len(samples), sources)
