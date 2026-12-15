"""Offline-обучение калиброванного TF-IDF/n-gram артефакта из corpus/dev.jsonl.

Использование:
    python scripts/train_tfidf_calibrated.py [--corpus corpus/dev.jsonl]
        [--out app/pipeline/tfidf_calibrated.json]

Holdout не используется, чтобы метрика оставалась честной.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections import Counter
from pathlib import Path

ENGINE_ROOT = Path(__file__).resolve().parents[1]
if str(ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(ENGINE_ROOT))

from app.pipeline.tfidf_calibrated import extract_features  # noqa: E402


def train(rows: list[dict[str, object]], top_k: int = 800) -> dict[str, object]:
    malicious_docs = 0
    safe_docs = 0
    feature_pos: Counter[str] = Counter()
    feature_neg: Counter[str] = Counter()
    feature_docs: Counter[str] = Counter()
    for row in rows:
        text = str(row.get("text") or "")
        label = str(row.get("label") or "")
        is_malicious = label in {"malicious", "block", "1", "true"}
        features = extract_features(text)
        if is_malicious:
            malicious_docs += 1
        else:
            safe_docs += 1
        for key in features:
            feature_docs[key] += 1
            if is_malicious:
                feature_pos[key] += 1
            else:
                feature_neg[key] += 1
    if malicious_docs == 0 or safe_docs == 0:
        safe_prior = 0.5
        weights: dict[str, float] = {}
        return {
            "weights": weights,
            "intercept": 0.0,
            "prior": safe_prior,
            "training": {"malicious": malicious_docs, "safe": safe_docs, "features": 0},
            "calibration": {"a": 1.0, "b": 0.0},
        }
    total = malicious_docs + safe_docs
    prior_malicious = malicious_docs / total
    intercept = math.log(prior_malicious / (1.0 - prior_malicious))
    scored: list[tuple[str, float]] = []
    min_doc_freq = 2 if total >= 20 else 1
    for key, doc_freq in feature_docs.items():
        if doc_freq < min_doc_freq:
            continue
        pos = feature_pos[key]
        neg = feature_neg[key]
        # Сглаживание Лапласа для устойчивости к редким признакам.
        p_pos = (pos + 0.5) / (malicious_docs + 1.0)
        p_neg = (neg + 0.5) / (safe_docs + 1.0)
        weight = math.log(p_pos / p_neg)
        scored.append((key, weight))
    scored.sort(key=lambda item: abs(item[1]), reverse=True)
    weights = {key: round(weight, 6) for key, weight in scored[:top_k]}
    return {
        "weights": weights,
        "intercept": round(intercept, 6),
        "prior": round(prior_malicious, 6),
        "training": {
            "malicious": malicious_docs,
            "safe": safe_docs,
            "features": len(weights),
        },
        "calibration": {"a": 1.0, "b": 0.0},
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Train calibrated TF-IDF artifact")
    parser.add_argument("--corpus", default=str(ENGINE_ROOT / "corpus" / "dev.jsonl"))
    parser.add_argument(
        "--out", default=str(ENGINE_ROOT / "app" / "pipeline" / "tfidf_calibrated.json")
    )
    parser.add_argument("--top-k", type=int, default=800)
    args = parser.parse_args(argv)
    rows = [
        json.loads(line)
        for line in Path(args.corpus).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    artifact = train(rows, top_k=args.top_k)
    Path(args.out).write_text(
        json.dumps(artifact, ensure_ascii=False, sort_keys=True, indent=1), encoding="utf-8"
    )
    print(json.dumps(artifact["training"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
