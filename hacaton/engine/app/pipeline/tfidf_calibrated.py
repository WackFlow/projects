"""Offline-trained калиброванный TF-IDF/n-gram классификатор (лёгкий scoring для L1/L2 deflection)."""

from __future__ import annotations

import json
import math
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.pipeline.normalize import normalize_text

ARTIFACT_PATH = Path(__file__).resolve().parent / "tfidf_calibrated.json"


@lru_cache(maxsize=4)
def _load_artifact(path: str, mtime: float) -> dict[str, Any]:
    _ = mtime
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"weights": {}, "intercept": 0.0, "calibration": {"a": 1.0, "b": 0.0}}
    if not isinstance(data, dict):
        return {"weights": {}, "intercept": 0.0, "calibration": {"a": 1.0, "b": 0.0}}
    return data


def load_artifact(path: Path | None = None) -> dict[str, Any]:
    target = path or ARTIFACT_PATH
    try:
        mtime = target.stat().st_mtime
    except OSError:
        mtime = 0.0
    return _load_artifact(str(target), mtime)


def extract_features(text: str) -> dict[str, float]:
    normalized = normalize_text(text)
    words = normalized.split()
    if not words:
        return {}
    features: dict[str, float] = {}
    for word in words:
        key = f"w:{word}"
        features[key] = min(3.0, features.get(key, 0.0) + 1.0)
    for index in range(len(words) - 1):
        key = f"b:{words[index]}_{words[index + 1]}"
        features[key] = min(2.0, features.get(key, 0.0) + 1.0)
    compact = " ".join(words)
    for index in range(max(0, len(compact) - 2)):
        gram = compact[index : index + 3]
        if " " in gram:
            continue
        key = f"c:{gram}"
        features[key] = min(2.0, features.get(key, 0.0) + 1.0)
    return features


def _norm_key(key: str) -> float:
    return math.sqrt(sum(weight * weight for weight in extract_features(key).values())) or 1.0


def score_text(text: str, *, path: Path | None = None) -> float:
    artifact = load_artifact(path)
    weights = artifact.get("weights") or {}
    if not isinstance(weights, dict) or not weights:
        return 0.5
    features = extract_features(text)
    if not features:
        return 0.5
    total = float(artifact.get("intercept") or 0.0)
    for key, count in features.items():
        weight = weights.get(key)
        if weight is not None:
            total += float(weight) * min(count, 3.0)
    calibration = artifact.get("calibration") or {}
    a = float(calibration.get("a", 1.0) or 1.0)
    b = float(calibration.get("b", 0.0) or 0.0)
    logit = max(-20.0, min(20.0, a * total + b))
    return 1.0 / (1.0 + math.exp(-logit))


def clear_cache() -> None:
    _load_artifact.cache_clear()
