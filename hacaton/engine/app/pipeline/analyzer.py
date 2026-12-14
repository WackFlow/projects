"""Слой L1: нормализация, правила, ссылки, стоп-слова, агрегация."""

from __future__ import annotations

from dataclasses import dataclass, field

from app.pipeline.base import AnalysisInput, Category, Finding, Verdict, aggregate
from app.pipeline.links_detector import detect_links
from app.pipeline.lists import LinkLists, load_link_lists
from app.pipeline.rules import default_rules, detect_custom_stop_words, detect_rules


@dataclass(slots=True)
class L1Result:
    findings: list[Finding] = field(default_factory=list)
    verdict: Verdict | None = None


def analyze_l1(
    message: AnalysisInput,
    *,
    review_threshold: int = 40,
    block_threshold: int = 70,
    lists: LinkLists | None = None,
    enabled_categories: set[str] | None = None,
    extra_deny_domains: frozenset[str] = frozenset(),
    extra_deny_channels: frozenset[str] = frozenset(),
    rules_dir: str | None = None,
) -> L1Result:
    link_lists = lists or load_link_lists()
    findings: list[Finding] = []
    findings.extend(detect_rules(message.text))
    if rules_dir is not None:
        from pathlib import Path

        from app.pipeline.rules import detect_rules as dr
        from app.pipeline.rules import load_rules

        findings = dr(message.text, load_rules(Path(rules_dir)))
    findings.extend(
        detect_links(
            message.text,
            message.urls,
            lists=link_lists,
            extra_deny_domains=extra_deny_domains,
            extra_deny_channels=extra_deny_channels,
        )
    )
    findings.extend(detect_custom_stop_words(message.text, message.stop_words))
    if enabled_categories is not None:
        findings = [f for f in findings if f.category.value in enabled_categories]
    verdict = aggregate(
        findings,
        review_threshold=review_threshold,
        block_threshold=block_threshold,
    )
    return L1Result(findings=findings, verdict=verdict)


def detect_l1_categories(
    text: str,
    *,
    review_threshold: int = 40,
) -> tuple[Verdict, set[Category]]:
    result = analyze_l1(
        AnalysisInput(text=text),
        review_threshold=review_threshold,
        lists=load_link_lists(),
    )
    assert result.verdict is not None
    predicted = {
        f.category
        for f in result.findings
        if f.score >= review_threshold or f.force_action == "block"
    }
    return result.verdict, predicted


__all__ = ["L1Result", "analyze_l1", "default_rules", "detect_l1_categories"]
