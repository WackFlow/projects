"""Слой L1: нормализация, правила, ссылки, текстовые правила чата, агрегация."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.pipeline.base import AnalysisInput, Category, Finding, Verdict, aggregate
from app.pipeline.links_detector import detect_links
from app.pipeline.lists import LinkLists, load_link_lists
from app.pipeline.rules import (
    default_rules,
    detect_custom_rules,
    detect_custom_stop_words,
    detect_rules,
    load_rules,
)


@dataclass(slots=True)
class L1Result:
    findings: list[Finding] = field(default_factory=list)
    verdict: Verdict | None = None


def _deduplicate(findings: list[Finding]) -> list[Finding]:
    result: list[Finding] = []
    seen: set[tuple[str, str, str, str | None]] = set()
    for finding in findings:
        key = (
            finding.rule_id,
            finding.category.value,
            finding.detector,
            finding.evidence,
        )
        if key in seen:
            continue
        seen.add(key)
        result.append(finding)
    return result


def analyze_l1(
    message: AnalysisInput,
    *,
    review_threshold: int = 40,
    block_threshold: int = 70,
    lists: LinkLists | None = None,
    enabled_categories: set[str] | None = None,
    extra_deny_domains: frozenset[str] = frozenset(),
    extra_deny_channels: frozenset[str] = frozenset(),
    extra_deny_invites: frozenset[str] = frozenset(),
    link_policy: dict[str, Any] | None = None,
    rules_dir: str | None = None,
) -> L1Result:
    link_lists = lists or load_link_lists()
    findings: list[Finding] = []
    if rules_dir is not None:
        findings.extend(detect_rules(message.text, load_rules(Path(rules_dir))))
    else:
        findings.extend(detect_rules(message.text))
    findings.extend(
        detect_links(
            message.text,
            message.urls,
            lists=link_lists,
            extra_deny_domains=extra_deny_domains,
            extra_deny_channels=extra_deny_channels,
            extra_deny_invites=extra_deny_invites,
            link_policy=link_policy,
        )
    )
    findings.extend(detect_custom_stop_words(message.text, message.stop_words))
    chat_rules_text = "\n".join(
        text for text in (message.custom_rules_text, message.rules_text) if text and text.strip()
    )
    findings.extend(detect_custom_rules(message.text, chat_rules_text))
    findings = _deduplicate(findings)
    if enabled_categories is not None:
        findings = [finding for finding in findings if finding.category.value in enabled_categories]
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
        finding.category
        for finding in result.findings
        if finding.score >= review_threshold or finding.force_action == "block"
    }
    return result.verdict, predicted


__all__ = ["L1Result", "analyze_l1", "default_rules", "detect_l1_categories"]
