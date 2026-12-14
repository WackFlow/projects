"""Оркестрация L0–L2 для проверки текста (playground, API check, события)."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.cache.base import Cache, get_cache
from app.config import get_settings
from app.core.events import CheckRequest, CheckResponse
from app.pipeline.analyzer import analyze_l1
from app.pipeline.base import (
    AnalysisInput,
    Category,
    Finding,
    Verdict,
    VerdictAction,
    aggregate,
    as_dict,
    score_to_severity,
)
from app.pipeline.lists import LinkLists, load_link_lists
from app.pipeline.normalize import normalize_text
from app.services.link_intel import expand_shorteners
from app.services.llm_client import JudgeDecision, judge_message
from app.services.settings import get_blacklist_values, get_llm_config


@dataclass(slots=True)
class AnalysisOutcome:
    findings: list[Finding] = field(default_factory=list)
    verdict: Verdict | None = None
    layer: str = "L1"
    explanation: str = ""
    trace: dict[str, Any] = field(default_factory=dict)
    layers: list[str] = field(default_factory=lambda: ["L1"])
    llm_used: bool = False
    tokens_saved: int = 0
    latency_ms: int = 0

    @property
    def action(self) -> str:
        return self.verdict.action.value if self.verdict else "allow"

    @property
    def score(self) -> int:
        return self.verdict.score if self.verdict else 0

    @property
    def category(self) -> str | None:
        if self.verdict and self.verdict.top:
            return self.verdict.top.category.value
        return None

    @property
    def categories(self) -> list[str]:
        if not self.verdict:
            return []
        return [c.value for c in self.verdict.categories]


async def analyze_text(
    session: AsyncSession,
    *,
    text: str,
    urls: tuple[str, ...] = (),
    review_threshold: int = 40,
    block_threshold: int = 70,
    custom_rules_text: str = "",
    stop_words: list[str] | None = None,
    enabled_categories: set[str] | None = None,
    org_id: int | None = None,
    network_id: int | None = None,
    use_llm: bool = True,
    cache: Cache | None = None,
    lists: LinkLists | None = None,
    context: list[str] | None = None,
) -> AnalysisOutcome:
    started = time.perf_counter()
    cache = cache or get_cache()
    settings = get_settings()
    trace: dict[str, Any] = {"L0": {"normalized_empty": not bool(normalize_text(text))}}
    if not text.strip():
        verdict = aggregate([], review_threshold=review_threshold, block_threshold=block_threshold)
        return AnalysisOutcome(
            findings=[],
            verdict=verdict,
            layer="L0",
            explanation="Пустое сообщение",
            trace=trace,
            layers=["L0"],
            tokens_saved=50,
            latency_ms=0,
        )

    extra_domains = await get_blacklist_values(
        session, org_id=org_id, network_id=network_id, kinds=("domain",)
    )
    extra_channels = await get_blacklist_values(
        session, org_id=org_id, network_id=network_id, kinds=("channel",)
    )
    expanded_urls = urls
    if urls and settings.rate_limit_api_key_per_minute > 0:
        expanded = await expand_shorteners(urls, cache)
        if expanded:
            expanded_urls = (*urls, *expanded)

    l1 = analyze_l1(
        AnalysisInput(
            text=text,
            urls=expanded_urls,
            custom_rules_text=custom_rules_text,
            stop_words=stop_words or [],
        ),
        review_threshold=review_threshold,
        block_threshold=block_threshold,
        lists=lists or load_link_lists(),
        enabled_categories=enabled_categories,
        extra_deny_domains=extra_domains,
        extra_deny_channels=extra_channels,
    )
    assert l1.verdict is not None
    base_verdict = l1.verdict
    trace["L1"] = {
        "findings": [as_dict(f) for f in l1.findings],
        "score": base_verdict.score,
        "action": base_verdict.action.value,
    }

    findings = list(l1.findings)
    final_verdict = base_verdict
    llm_used = False
    tokens_saved = 0
    explanation = ""
    if base_verdict.top is not None:
        explanation = base_verdict.top.explain or base_verdict.top.title

    borderline_low = max(15, int(review_threshold * 0.5))
    needs_llm = bool(
        use_llm
        and (
            (custom_rules_text or "").strip() != ""
            or (borderline_low <= base_verdict.score < block_threshold)
        )
    )
    judge_trace: dict[str, Any] = {"called": False, "used": False}
    if needs_llm:
        config = await get_llm_config(session, org_id)
        judge_trace["called"] = True
        outcome = await judge_message(
            text=text,
            rules_text=custom_rules_text,
            context=context or [],
            config=config,
            cache=cache,
            org_id=org_id,
        )
        if outcome is not None:
            decision: JudgeDecision = outcome.decision
            llm_used = True
            judge_trace.update(
                {
                    "used": True,
                    "cached": outcome.cached,
                    "verdict": decision.verdict,
                    "risk_score": decision.risk_score,
                    "category": decision.category,
                    "explanation": decision.explanation,
                }
            )
            if outcome.cached:
                tokens_saved = max(50, len(text) // 4 + 200)
            if decision.verdict == "allow":
                if base_verdict.action is not VerdictAction.BLOCK:
                    final_verdict = Verdict(
                        score=min(base_verdict.score, max(0, review_threshold - 1)),
                        action=VerdictAction.ALLOW,
                        findings=base_verdict.findings,
                        categories=(),
                        top=base_verdict.top,
                    )
                    explanation = decision.explanation or explanation
            else:
                try:
                    cat = Category(decision.category)
                except ValueError:
                    cat = base_verdict.top.category if base_verdict.top else Category.RULES
                if decision.verdict == "block":
                    score = max(decision.risk_score, block_threshold)
                else:
                    score = max(decision.risk_score, review_threshold)
                score = min(100, score)
                judge_finding = Finding(
                    rule_id="llm_judge",
                    title="Вердикт LLM-судьи",
                    category=cat,
                    severity=score_to_severity(score),
                    score=score,
                    detector="llm",
                    explain=decision.explanation or "LLM-судья обнаружил нарушение",
                )
                findings.append(judge_finding)
                final_verdict = aggregate(
                    findings,
                    review_threshold=review_threshold,
                    block_threshold=block_threshold,
                )
                explanation = judge_finding.explain or explanation
    trace["L2"] = judge_trace
    trace["decision"] = {
        "verdict": final_verdict.action.value,
        "score": final_verdict.score,
        "categories": [c.value for c in final_verdict.categories],
    }

    layers = ["L1"]
    if llm_used:
        layers.append("L2")
    if (not llm_used and not needs_llm) or not llm_used:
        tokens_saved = max(50, len(text) // 4 + 300)

    latency_ms = int((time.perf_counter() - started) * 1000)
    return AnalysisOutcome(
        findings=findings,
        verdict=final_verdict,
        layer="L2" if llm_used else "L1",
        explanation=explanation,
        trace=trace,
        layers=layers,
        llm_used=llm_used,
        tokens_saved=tokens_saved,
        latency_ms=latency_ms,
    )


async def check_request(
    session: AsyncSession,
    req: CheckRequest,
    *,
    org_id: int | None = None,
    review_threshold: int | None = None,
    block_threshold: int | None = None,
    custom_rules_text: str | None = None,
    stop_words: list[str] | None = None,
    cache: Cache | None = None,
) -> CheckResponse:
    outcome = await analyze_text(
        session,
        text=req.text,
        urls=tuple(req.urls),
        review_threshold=review_threshold if review_threshold is not None else req.review_threshold,
        block_threshold=block_threshold if block_threshold is not None else req.block_threshold,
        custom_rules_text=custom_rules_text if custom_rules_text is not None else req.rules_text,
        stop_words=stop_words if stop_words is not None else req.stop_words,
        org_id=org_id if org_id is not None else req.org_id,
        use_llm=req.use_llm,
        cache=cache,
    )
    return CheckResponse(
        verdict=outcome.action,
        action=outcome.action,
        score=outcome.score,
        category=outcome.category,
        categories=outcome.categories,
        explanation=outcome.explanation,
        findings=[as_dict(f) for f in outcome.findings],
        trace=outcome.trace,
        layers=outcome.layers,
        llm_used=outcome.llm_used,
        tokens_saved=outcome.tokens_saved,
        latency_ms=outcome.latency_ms,
    )
