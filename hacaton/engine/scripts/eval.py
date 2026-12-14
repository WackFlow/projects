"""Оценка качества L1 на корпусе: precision, recall, FP по категориям."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

ENGINE_ROOT = Path(__file__).resolve().parents[1]
if str(ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(ENGINE_ROOT))

from app.pipeline.analyzer import analyze_l1
from app.pipeline.base import AnalysisInput
from app.pipeline.lists import load_link_lists

CATEGORIES = [
    "PHISHING",
    "RECRUITMENT",
    "SCAM",
    "SPAM",
    "TOXICITY",
]


def load_corpus(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        rows.append(json.loads(line))
    return rows


def evaluate(rows: list[dict[str, Any]], review_threshold: int = 40) -> dict[str, Any]:
    lists = load_link_lists()
    tp: Counter[str] = Counter()
    fp: Counter[str] = Counter()
    fn: Counter[str] = Counter()
    total_by_cat: Counter[str] = Counter()
    safe_total = 0
    safe_fp = 0
    fp_examples: list[dict[str, Any]] = []
    fn_examples: list[dict[str, Any]] = []

    for row in rows:
        text = row["text"]
        label = row.get("label", "safe")
        true_cats = [c for c in row.get("categories", []) if c in CATEGORIES]
        result = analyze_l1(
            AnalysisInput(text=text), review_threshold=review_threshold, lists=lists
        )
        assert result.verdict is not None
        predicted = {
            f.category.value
            for f in result.findings
            if f.score >= review_threshold or f.force_action == "block"
        }
        flagged = result.verdict.action.value != "allow"

        if label == "safe":
            safe_total += 1
            if flagged:
                safe_fp += 1
                if len(fp_examples) < 15:
                    fp_examples.append(
                        {
                            "text": text,
                            "action": result.verdict.action.value,
                            "score": result.verdict.score,
                            "findings": [
                                [f.rule_id, f.score, f.category.value] for f in result.findings
                            ],
                        }
                    )
            continue

        for cat in true_cats:
            total_by_cat[cat] += 1
            if cat in predicted:
                tp[cat] += 1
            else:
                fn[cat] += 1
                if len(fn_examples) < 30:
                    fn_examples.append(
                        {
                            "text": text,
                            "category": cat,
                            "action": result.verdict.action.value,
                            "score": result.verdict.score,
                            "findings": [
                                [f.rule_id, f.score, f.category.value] for f in result.findings
                            ],
                        }
                    )
        for cat in predicted:
            if cat not in true_cats:
                fp[cat] += 1

    per_category: dict[str, Any] = {}
    for cat in CATEGORIES:
        total = total_by_cat[cat]
        recall = tp[cat] / total if total else 1.0
        precision_den = tp[cat] + fp[cat]
        precision = tp[cat] / precision_den if precision_den else 0.0
        per_category[cat] = {
            "total": total,
            "tp": tp[cat],
            "fn": fn[cat],
            "fp": fp[cat],
            "recall": round(recall, 4),
            "precision": round(precision, 4),
        }

    return {
        "total": len(rows),
        "safe_total": safe_total,
        "safe_fp": safe_fp,
        "safe_fp_rate": round(safe_fp / safe_total, 4) if safe_total else 0.0,
        "per_category": per_category,
        "fp_examples": fp_examples,
        "fn_examples": fn_examples[:20],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Оценка качества L1")
    parser.add_argument(
        "--corpus",
        default=str(ENGINE_ROOT / "corpus" / "holdout.jsonl"),
        help="путь к JSONL-корпусу",
    )
    parser.add_argument(
        "--thresholds",
        default=str(ENGINE_ROOT / "corpus" / "thresholds.json"),
        help="файл с порогами",
    )
    parser.add_argument("--enforce", action="store_true", help="падать при недоборе порогов")
    parser.add_argument("--json", action="store_true", help="вывести только JSON")
    parser.add_argument("--details", action="store_true", help="показать ошибки")
    parser.add_argument("--llm", action="store_true", help="прогон с LLM-судьёй (вручную)")
    args = parser.parse_args()

    rows = load_corpus(Path(args.corpus))
    metrics = evaluate(rows)
    if args.llm:
        metrics["llm_note"] = (
            "LLM-прогон выполняется через сервис движка (eval --llm требует запущенный LLM)"
        )
    if args.json:
        print(json.dumps(metrics, ensure_ascii=False, indent=2))
    else:
        print(f"Всего: {metrics['total']}, безопасных: {metrics['safe_total']}")
        print(
            f"FP на безопасных: {metrics['safe_fp']}/{metrics['safe_total']} "
            f"({metrics['safe_fp_rate'] * 100:.1f}%)"
        )
        for cat, stats in metrics["per_category"].items():
            print(
                f"  {cat:12s} recall={stats['recall']:.2f} ({stats['tp']}/{stats['total']}) "
                f"precision={stats['precision']:.2f} fp={stats['fp']}"
            )
        if args.details:
            print("\nFP:")
            for row in metrics["fp_examples"]:
                print(" ", row["score"], row["text"][:100], row["findings"][:3])
            print("\nFN:")
            for row in metrics["fn_examples"]:
                print(" ", row["category"], row["score"], row["text"][:100], row["findings"][:2])

    if args.enforce:
        thresholds_path = Path(args.thresholds)
        if not thresholds_path.exists():
            print(f"Нет файла порогов: {thresholds_path}", file=sys.stderr)
            return 2
        thresholds = json.loads(thresholds_path.read_text(encoding="utf-8"))
        failures: list[str] = []
        max_fp = float(thresholds.get("max_safe_fp", 0.05))
        if metrics["safe_fp_rate"] > max_fp:
            failures.append(f"FP {metrics['safe_fp_rate']:.3f} > {max_fp:.3f}")
        for cat, minimum in thresholds.get("min_recall", {}).items():
            actual = metrics["per_category"][cat]["recall"]
            if actual < float(minimum):
                failures.append(f"{cat} recall {actual:.2f} < {minimum}")
        if failures:
            print("ПОРОГИ НЕ ВЫПОЛНЕНЫ: " + "; ".join(failures), file=sys.stderr)
            return 1
        print("Пороги выполнены.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
