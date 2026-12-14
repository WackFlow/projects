"""Базовые типы ядра анализа."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Protocol, runtime_checkable

MAX_SCORE = 100
CROSS_CATEGORY_BONUS = 10
CROSS_CATEGORY_BONUS_CAP = 20


class Category(str, Enum):
    PHISHING = "PHISHING"
    RECRUITMENT = "RECRUITMENT"
    SCAM = "SCAM"
    SPAM = "SPAM"
    TOXICITY = "TOXICITY"
    RULES = "RULES"


CATEGORY_LABELS: dict[Category, str] = {
    Category.PHISHING: "Фишинг и опасные ссылки",
    Category.RECRUITMENT: "Вербовка и опасные призывы",
    Category.SCAM: "Мошенничество и дропы",
    Category.SPAM: "Спам, рейды и накрутка",
    Category.TOXICITY: "Токсичность, травля, доксинг",
    Category.RULES: "Нарушение правил чата",
}


class Severity(str, Enum):
    INFO = "INFO"
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"

    @classmethod
    def from_score(cls, score: int) -> Severity:
        for severity, (low, high) in SEVERITY_RANGES.items():
            if low <= score <= high:
                return severity
        raise ValueError(f"score вне 0..{MAX_SCORE}: {score}")


SEVERITY_RANGES: dict[Severity, tuple[int, int]] = {
    Severity.INFO: (0, 9),
    Severity.LOW: (10, 29),
    Severity.MEDIUM: (30, 49),
    Severity.HIGH: (50, 69),
    Severity.CRITICAL: (70, 100),
}


class VerdictAction(str, Enum):
    ALLOW = "allow"
    REVIEW = "review"
    BLOCK = "block"


@dataclass(frozen=True, slots=True)
class Finding:
    rule_id: str
    title: str
    category: Category
    severity: Severity
    score: int
    detector: str
    explain: str = ""
    evidence: str | None = None
    force_action: str | None = None
    sensitive: bool = False
    context: str | None = None

    def __post_init__(self) -> None:
        if not 0 <= self.score <= MAX_SCORE:
            raise ValueError(f"{self.rule_id}: score вне 0..{MAX_SCORE}")


@dataclass(frozen=True, slots=True)
class LinkInfo:
    kind: str
    normalized: str
    domain: str | None = None
    username: str | None = None
    invite_hash: str | None = None
    is_shortener: bool = False
    host: str | None = None


@dataclass(frozen=True, slots=True)
class Verdict:
    score: int
    action: VerdictAction
    findings: tuple[Finding, ...] = ()
    categories: tuple[Category, ...] = ()
    no_punish: bool = False
    forced: bool = False
    top: Finding | None = None

    @property
    def triggered(self) -> bool:
        return bool(self.findings)


def aggregate(
    findings: Sequence[Finding],
    *,
    review_threshold: int = 40,
    block_threshold: int = 70,
) -> Verdict:
    items = tuple(findings)
    categories = tuple(sorted({f.category for f in items}, key=lambda c: c.value))
    base = max((f.score for f in items), default=0)
    bonus_categories = {f.category for f in items if f.context is None}
    bonus = min(
        CROSS_CATEGORY_BONUS * max(0, len(bonus_categories) - 1),
        CROSS_CATEGORY_BONUS_CAP,
    )
    score = min(MAX_SCORE, base + bonus)
    forced = any(f.force_action == "block" for f in items)
    no_punish = bool(items) and all(f.sensitive for f in items)
    if forced:
        action = VerdictAction.BLOCK
    elif no_punish:
        action = VerdictAction.REVIEW
    elif score >= block_threshold:
        action = VerdictAction.BLOCK
    elif score >= review_threshold:
        action = VerdictAction.REVIEW
    else:
        action = VerdictAction.ALLOW
    top = max(items, key=lambda f: (f.score, f.rule_id)) if items else None
    return Verdict(
        score=score,
        action=action,
        findings=items,
        categories=categories,
        no_punish=no_punish,
        forced=forced,
        top=top,
    )


@dataclass
class AnalysisInput:
    text: str
    urls: tuple[str, ...] = ()
    forwarded_from: str | None = None
    author_username: str | None = None
    author_id: str | None = None
    custom_rules_text: str = ""
    rules_text: str = ""
    stop_words: list[str] = field(default_factory=list)


@runtime_checkable
class Detector(Protocol):
    name: str

    def detect(self, content: AnalysisInput) -> list[Finding]: ...


def score_to_severity(score: int) -> Severity:
    clamped = max(0, min(MAX_SCORE, score))
    return Severity.from_score(clamped)


def as_dict(finding: Finding) -> dict[str, Any]:
    return {
        "rule_id": finding.rule_id,
        "title": finding.title,
        "category": finding.category.value,
        "severity": finding.severity.value,
        "score": finding.score,
        "detector": finding.detector,
        "explain": finding.explain,
        "evidence": finding.evidence,
    }
