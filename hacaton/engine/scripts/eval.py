"""Честная оценка L1 на закрытом holdout и fixture текстовых правил чата.

Скрипт не выводит и не сохраняет тексты сообщений: только агрегированные метрики,
количество примеров и сработавшие rule_id (для отладки без раскрытия корпуса).
"""

from __future__ import annotations

import argparse
import io
import json
import math
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

if isinstance(sys.stdout, io.TextIOWrapper):
    sys.stdout.reconfigure(encoding="utf-8")
if isinstance(sys.stderr, io.TextIOWrapper):
    sys.stderr.reconfigure(encoding="utf-8")

ENGINE_ROOT = Path(__file__).resolve().parents[1]
if str(ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(ENGINE_ROOT))

from app.pipeline.analyzer import analyze_l1
from app.pipeline.base import AnalysisInput, Category
from app.pipeline.lists import LinkLists, load_link_lists

HOLDOUT_CATEGORIES = (
    "PHISHING",
    "RECRUITMENT",
    "SCAM",
    "SPAM",
    "TOXICITY",
)
REPORT_CATEGORIES = (*HOLDOUT_CATEGORIES, "RULES")
STATIC_CATEGORY_VALUES = {category.value for category in Category} - {"RULES"}


@dataclass(slots=True)
class EvalRecord:
    label: str
    true_categories: tuple[str, ...]
    predicted_categories: frozenset[str]
    flagged: bool
    findings: tuple[tuple[str, int, str], ...] = ()


@dataclass(slots=True)
class CategoryStats:
    total: int = 0
    predicted: int = 0
    tp: int = 0
    fp: int = 0
    fn: int = 0

    @property
    def precision(self) -> float:
        denominator = self.tp + self.fp
        return self.tp / denominator if denominator else 0.0

    @property
    def recall(self) -> float:
        return self.tp / self.total if self.total else 0.0

    @property
    def f1(self) -> float:
        p = self.precision
        r = self.recall
        return 2 * p * r / (p + r) if (p + r) else 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "total": self.total,
            "predicted": self.predicted,
            "tp": self.tp,
            "fp": self.fp,
            "fn": self.fn,
            "precision": round(self.precision, 4),
            "recall": round(self.recall, 4),
            "f1": round(self.f1, 4),
        }


@dataclass(slots=True)
class RulesFixtureCase:
    id: str
    text: str
    label: str
    categories: tuple[str, ...]
    rules_text: str = ""
    stop_words: list[str] = field(default_factory=list)
    source: str = "rules-policy-fixture"


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line_no, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}:{line_no}: некорректный JSON: {exc}") from exc
        if not isinstance(row, dict):
            raise ValueError(f"{path}:{line_no}: ожидался JSON-объект")
        rows.append(row)
    return rows


def _row_categories(row: dict[str, Any]) -> tuple[str, ...]:
    raw = row.get("categories", [])
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        return ()
    return tuple(str(item) for item in raw)


def evaluate_rows(
    rows: list[dict[str, Any]],
    *,
    review_threshold: int = 40,
    lists: LinkLists | None = None,
    categories: tuple[str, ...] = HOLDOUT_CATEGORIES,
    include_all_known: bool = True,
) -> tuple[list[EvalRecord], dict[str, CategoryStats], int, int]:
    link_lists = lists or load_link_lists()
    records: list[EvalRecord] = []
    stats = {category: CategoryStats() for category in categories}
    safe_total = 0
    safe_fp = 0
    known_categories = set(categories)
    if include_all_known:
        known_categories = set(REPORT_CATEGORIES)
    for row in rows:
        text = str(row.get("text", ""))
        label = str(row.get("label", "safe"))
        true_categories = tuple(c for c in _row_categories(row) if c in categories)
        rules_text = str(row.get("rules_text", ""))
        stop_words = [str(item) for item in row.get("stop_words", []) if str(item).strip()]
        result = analyze_l1(
            AnalysisInput(
                text=text,
                custom_rules_text=rules_text,
                stop_words=stop_words,
            ),
            review_threshold=review_threshold,
            lists=link_lists,
        )
        assert result.verdict is not None
        predicted = {
            finding.category.value
            for finding in result.findings
            if finding.category.value in known_categories
            and (finding.score >= review_threshold or finding.force_action == "block")
        }
        flagged = result.verdict.action.value != "allow"
        records.append(
            EvalRecord(
                label=label,
                true_categories=true_categories,
                predicted_categories=frozenset(predicted),
                flagged=flagged,
                findings=tuple(
                    (finding.rule_id, finding.score, finding.category.value)
                    for finding in result.findings
                ),
            )
        )
        if label == "safe":
            safe_total += 1
            if flagged:
                safe_fp += 1
            for category in predicted:
                if category in stats:
                    stats[category].fp += 1
                    stats[category].predicted += 1
            continue
        for category in categories:
            if category in true_categories:
                stats[category].total += 1
        for category in categories:
            if category in predicted:
                stats[category].predicted += 1
                if category in true_categories:
                    stats[category].tp += 1
                else:
                    stats[category].fp += 1
        for category in true_categories:
            if category not in predicted:
                stats[category].fn += 1
    return records, stats, safe_total, safe_fp


def _overall(
    records: list[EvalRecord],
    stats: dict[str, CategoryStats],
    safe_total: int,
    safe_fp: int,
) -> dict[str, Any]:
    malicious = [record for record in records if record.label != "safe"]
    malicious_flagged = sum(1 for record in malicious if record.flagged)
    malicious_any_expected_category = sum(
        1
        for record in malicious
        if record.predicted_categories.intersection(record.true_categories)
    )
    malicious_wrong_category = sum(
        1
        for record in malicious
        if record.predicted_categories
        and not record.predicted_categories.intersection(record.true_categories)
    )
    precisions = [item.precision for item in stats.values() if item.tp + item.fp > 0]
    recalls = [item.recall for item in stats.values() if item.total > 0]
    f1s = [item.f1 for item in stats.values() if item.total > 0]
    return {
        "malicious_total": len(malicious),
        "malicious_flagged": malicious_flagged,
        "malicious_detection_rate": round(malicious_flagged / len(malicious), 4)
        if malicious
        else 0.0,
        "malicious_expected_category_hits": malicious_any_expected_category,
        "malicious_wrong_category_only": malicious_wrong_category,
        "safe_total": safe_total,
        "safe_fp": safe_fp,
        "safe_fp_rate": round(safe_fp / safe_total, 4) if safe_total else 0.0,
        "macro_precision_by_reported_categories": round(sum(precisions) / len(precisions), 4)
        if precisions
        else 0.0,
        "macro_recall": round(sum(recalls) / len(recalls), 4) if recalls else 0.0,
        "macro_f1": round(sum(f1s) / len(f1s), 4) if f1s else 0.0,
    }


def _binary_threat_vs_safe(
    records: list[EvalRecord],
    safe_total: int,
    safe_fp: int,
) -> dict[str, Any]:
    threats = [record for record in records if record.label != "safe"]
    tp = sum(1 for record in threats if record.flagged)
    fn = len(threats) - tp
    fp = safe_fp
    tn = safe_total - fp
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {
        "positive_class": "threat",
        "decision_rule": "verdict.action != allow",
        "threat_total": len(threats),
        "safe_total": safe_total,
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
        "safe_fp_rate": round(fp / safe_total, 4) if safe_total else 0.0,
    }


def _cross_category(records: list[EvalRecord]) -> dict[str, Any]:
    malicious = [record for record in records if record.label != "safe"]
    predictions = 0
    rows = 0
    wrong_only = 0
    for record in malicious:
        wrong = record.predicted_categories.difference(record.true_categories)
        if wrong:
            rows += 1
            predictions += len(wrong)
        if record.predicted_categories and not record.predicted_categories.intersection(
            record.true_categories
        ):
            wrong_only += 1
    return {
        "predictions": predictions,
        "rows": rows,
        "wrong_category_only_rows": wrong_only,
    }


def evaluate_holdout(
    rows: list[dict[str, Any]],
    *,
    review_threshold: int = 40,
    lists: LinkLists | None = None,
) -> dict[str, Any]:
    records, stats, safe_total, safe_fp = evaluate_rows(
        rows,
        review_threshold=review_threshold,
        lists=lists,
        categories=HOLDOUT_CATEGORIES,
        include_all_known=False,
    )
    overall = _overall(records, stats, safe_total, safe_fp)
    return {
        "total_rows": len(rows),
        "labels": {
            "malicious": sum(1 for row in rows if row.get("label") != "safe"),
            "safe": safe_total,
        },
        "sources": sorted({str(row.get("source", "unknown")) for row in rows}),
        "overall": overall,
        "per_category": {category: stats[category].as_dict() for category in HOLDOUT_CATEGORIES},
        "binary_threat_vs_safe": _binary_threat_vs_safe(records, safe_total, safe_fp),
        "cross_category": _cross_category(records),
    }


def evaluate_rules_fixture(
    path: Path,
    *,
    review_threshold: int = 40,
    lists: LinkLists | None = None,
) -> dict[str, Any]:
    if not path.exists():
        return {
            "available": False,
            "path": str(path),
            "per_category": {
                "RULES": CategoryStats().as_dict(),
            },
        }
    rows = load_jsonl(path)
    records, stats, safe_total, safe_fp = evaluate_rows(
        rows,
        review_threshold=review_threshold,
        lists=lists,
        categories=("RULES",),
        include_all_known=False,
    )
    overall = _overall(records, stats, safe_total, safe_fp)
    return {
        "available": True,
        "path": str(path.relative_to(ENGINE_ROOT))
        if path.is_relative_to(ENGINE_ROOT)
        else str(path),
        "note": "Отдельный fixture текстовых правил чата; не входит в закрытый holdout L1.",
        "total_rows": len(rows),
        "overall": overall,
        "per_category": {"RULES": stats["RULES"].as_dict()},
        "binary_threat_vs_safe": _binary_threat_vs_safe(records, safe_total, safe_fp),
        "cross_category": _cross_category(records),
    }


def _validate_thresholds(thresholds: dict[str, Any]) -> None:
    if not isinstance(thresholds, dict):
        raise ValueError("Конфиг порогов должен быть JSON-объектом")
    if "max_safe_fp" not in thresholds:
        raise ValueError("В конфиге порогов отсутствует max_safe_fp (fail-closed)")
    max_safe_fp = thresholds["max_safe_fp"]
    if (
        isinstance(max_safe_fp, bool)
        or not isinstance(max_safe_fp, (int, float))
        or not math.isfinite(float(max_safe_fp))
        or not 0.0 <= float(max_safe_fp) <= 1.0
    ):
        raise ValueError("max_safe_fp должен быть числом в диапазоне [0, 1]")
    min_recall = thresholds.get("min_recall")
    if not isinstance(min_recall, dict):
        raise ValueError("В конфиге порогов отсутствует объект min_recall (fail-closed)")
    for category in HOLDOUT_CATEGORIES:
        if category not in min_recall:
            raise ValueError(
                f"В min_recall отсутствует порог для категории {category} (fail-closed)"
            )
        value = min_recall[category]
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(float(value))
            or not 0.0 <= float(value) <= 1.0
        ):
            raise ValueError(f"min_recall.{category} должен быть числом в диапазоне [0, 1]")


def build_gate_result(
    holdout_report: dict[str, Any],
    thresholds: dict[str, Any],
    rules_report: dict[str, Any],
) -> dict[str, Any]:
    _validate_thresholds(thresholds)
    failed: list[str] = []
    min_recall = thresholds["min_recall"]
    max_safe_fp = float(thresholds["max_safe_fp"])
    per_category = holdout_report["per_category"]
    for category in HOLDOUT_CATEGORIES:
        required = float(min_recall[category])
        actual = float(per_category[category]["recall"])
        if actual < required:
            failed.append(f"recall {category}: {actual:.4f} < {required:.4f}")
    safe_fp_rate = float(holdout_report["overall"]["safe_fp_rate"])
    if safe_fp_rate > max_safe_fp:
        failed.append(f"safe_fp_rate: {safe_fp_rate:.4f} > {max_safe_fp:.4f}")

    if not isinstance(rules_report, dict) or not rules_report.get("available"):
        failed.append("rules_policy_fixture: файл недоступен")
    else:
        rules_category = rules_report.get("per_category", {}).get("RULES", {})
        rules_overall = rules_report.get("overall", {})
        rules_total = int(rules_category.get("total", 0) or 0)
        if rules_total <= 0:
            failed.append("rules_policy_fixture: нет примеров категории RULES")
        else:
            if "recall" not in rules_category:
                failed.append("rules_policy_fixture: отсутствует метрика recall")
            else:
                rules_recall = float(rules_category["recall"])
                if rules_recall < 1.0:
                    failed.append(f"rules_policy_fixture recall: {rules_recall:.4f} < 1.0000")
            if "safe_fp" not in rules_overall:
                failed.append("rules_policy_fixture: отсутствует метрика safe_fp")
            else:
                rules_safe_fp = int(rules_overall["safe_fp"] or 0)
                if rules_safe_fp > 0:
                    failed.append(f"rules_policy_fixture safe_fp: {rules_safe_fp} > 0")
    return {
        "thresholds": thresholds,
        "passed": not failed,
        "failed": failed,
    }


def _format_table(report: dict[str, Any]) -> str:
    lines: list[str] = []
    header = (
        f"{'CATEGORY':<13} {'N':>4} {'PRED':>5} {'TP':>4} {'FP':>4} {'FN':>4} "
        f"{'PREC':>7} {'RECL':>7} {'F1':>7}"
    )
    lines.append(header)
    lines.append("-" * len(header))
    for category in HOLDOUT_CATEGORIES:
        item = report["per_category"][category]
        lines.append(
            f"{category:<13} {item['total']:>4} {item['predicted']:>5} {item['tp']:>4} "
            f"{item['fp']:>4} {item['fn']:>4} {item['precision']:>7.4f} "
            f"{item['recall']:>7.4f} {item['f1']:>7.4f}"
        )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Оценка качества L1 и текстовых правил чата")
    parser.add_argument(
        "--corpus",
        default=str(ENGINE_ROOT / "corpus" / "holdout.jsonl"),
        help="путь к JSONL закрытого holdout",
    )
    parser.add_argument(
        "--rules-fixture",
        default=str(ENGINE_ROOT / "corpus" / "rules_policy_cases.jsonl"),
        help="путь к JSONL fixture правил чата",
    )
    parser.add_argument(
        "--thresholds",
        default=str(ENGINE_ROOT / "corpus" / "thresholds.json"),
        help="путь к JSON порогов",
    )
    parser.add_argument("--review-threshold", type=int, default=40)
    parser.add_argument("--report", default="", help="записать JSON-отчёт по этому пути")
    parser.add_argument("--enforce", action="store_true", help="вернуть код 1 при провале порогов")
    args = parser.parse_args()

    corpus_path = Path(args.corpus)
    thresholds_path = Path(args.thresholds)
    rules_fixture_path = Path(args.rules_fixture)
    rows = load_jsonl(corpus_path)
    thresholds = json.loads(thresholds_path.read_text(encoding="utf-8"))
    lists = load_link_lists()

    holdout_report = evaluate_holdout(
        rows,
        review_threshold=args.review_threshold,
        lists=lists,
    )
    rules_report = evaluate_rules_fixture(
        rules_fixture_path,
        review_threshold=args.review_threshold,
        lists=lists,
    )
    try:
        gates = build_gate_result(holdout_report, thresholds, rules_report)
    except ValueError as exc:
        print(f"ОШИБКА КОНФИГА ПОРОГОВ: {exc}", file=sys.stderr)
        return 1
    report = {
        "generated_at": datetime.now(UTC).isoformat(),
        "review_threshold": args.review_threshold,
        "holdout": holdout_report,
        "rules_policy_fixture": rules_report,
        "gates": gates,
    }

    print("== Закрытый holdout L1 (независимый субагент, без доступа к правилам) ==")
    print(_format_table(holdout_report))
    print()
    print(
        f"Всего: {holdout_report['total_rows']} | {holdout_report['labels']} | источники: {holdout_report['sources']}"
    )
    overall = holdout_report["overall"]
    print(
        f"Malicious flagged: {overall['malicious_flagged']}/{overall['malicious_total']} "
        f"({overall['malicious_detection_rate']:.4f}); "
        f"wrong-category-only: {overall['malicious_wrong_category_only']}; "
        f"safe FP: {overall['safe_fp']}/{overall['safe_total']} "
        f"({overall['safe_fp_rate']:.4f})"
    )
    print(
        f"Macro: precision={overall['macro_precision_by_reported_categories']:.4f} "
        f"recall={overall['macro_recall']:.4f} f1={overall['macro_f1']:.4f}"
    )
    binary = holdout_report["binary_threat_vs_safe"]
    cross_category = holdout_report["cross_category"]
    print(
        f"Binary threat vs safe: precision={binary['precision']:.4f} "
        f"recall={binary['recall']:.4f} f1={binary['f1']:.4f} "
        f"FP={binary['fp']}/{binary['safe_total']} "
        f"(rate={binary['safe_fp_rate']:.4f})"
    )
    print(
        f"Cross-category: predictions={cross_category['predictions']} "
        f"rows={cross_category['rows']} "
        f"wrong-category-only={cross_category['wrong_category_only_rows']}"
    )
    print()
    if rules_report.get("available"):
        rules = rules_report["per_category"]["RULES"]
        rules_overall = rules_report["overall"]
        print("== Текстовые правила чата RULES (отдельный policy fixture, не holdout) ==")
        print(
            f"{'RULES':<13} {rules['total']:>4} {rules['predicted']:>5} {rules['tp']:>4} "
            f"{rules['fp']:>4} {rules['fn']:>4} {rules['precision']:>7.4f} "
            f"{rules['recall']:>7.4f} {rules['f1']:>7.4f}"
        )
        print(
            f"RULES safe FP: {rules_overall['safe_fp']}/{rules_overall['safe_total']} "
            f"({rules_overall['safe_fp_rate']:.4f})"
        )
    else:
        print("== RULES: fixture не найден ==")
    print()
    if gates["passed"]:
        print("ПОРОГИ ПРОЙДЕНЫ")
    else:
        print("ПОРОГИ НЕ ПРОЙДЕНЫ:")
        for item in gates["failed"]:
            print(f"  - {item}")

    if args.report:
        report_path = Path(args.report)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(f"Отчёт записан: {report_path}")

    from app.services.llm_gate import run_builtin_gate

    l2_gate = run_builtin_gate()
    print(
        "Deterministic mock L2 gate: "
        + ("PASS" if l2_gate["passed"] else "FAIL " + ",".join(l2_gate["failed"]))
    )
    if not l2_gate["passed"]:
        return 1
    if args.enforce and not gates["passed"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
