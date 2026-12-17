"""Оркестрация L0–L2 для проверки текста (playground, API check, события)."""

from __future__ import annotations

import time
from dataclasses import dataclass, field, replace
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
from app.pipeline.normalize import MAX_TEXT_CHARS, normalize_text
from app.pipeline.tfidf_calibrated import score_text as tfidf_score_text
from app.services.llm_budget import (
    get_budget_state,
    get_ledger_entry,
    ledger_key,
    record_ledger_entry,
    record_llm_spend,
)
from app.services.llm_client import JudgeAttempt, JudgeDecision, judge_message_detailed
from app.services.llm_usage import get_daily_usage, record_llm_usage
from app.services.metrics_service import record_cache_hit, record_layer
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
    requires_manual_review: bool = False
    llm_status: str = "not_needed"
    llm_called: bool = False
    llm_cached: bool = False
    llm_skipped: bool = False
    llm_failed: bool = False
    llm_failure_reason: str | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_micros: int = 0
    llm_attempted: bool = False
    reason_code: str | None = None
    llm_provider: str | None = None
    llm_model: str | None = None
    llm_tier: str | None = None
    llm_prompt_version: str | None = None
    llm_deflected: bool = False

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


SOFT_BLOCK_THRESHOLD = 85


def _soft_risk(finding: Finding) -> bool:
    # Broad categories also contain ordinary insults and job offers.
    parts = set(finding.rule_id.split("_"))
    if finding.category == Category.TOXICITY:
        return bool(parts & {"threat", "threats", "selfharm", "harm", "hate", "slur"})
    if finding.category == Category.RECRUITMENT:
        return bool(parts & {"drug", "drugs", "stash"})
    return finding.category == Category.SCAM


def _soft_verdict(verdict: Verdict, *, quiet: bool) -> Verdict:
    if quiet:
        return replace(verdict, action=VerdictAction.ALLOW, forced=False)
    if verdict.score >= SOFT_BLOCK_THRESHOLD and any(map(_soft_risk, verdict.findings)):
        return replace(verdict, action=VerdictAction.BLOCK)
    if verdict.action == VerdictAction.BLOCK:
        return replace(verdict, action=VerdictAction.REVIEW, forced=False)
    return verdict


def _estimate_skipped_saved(text: str) -> int:
    return max(50, len(text) // 4 + 300)


def _estimate_cached_saved(text: str) -> int:
    return max(50, len(text) // 4 + 200)


async def _record_usage(
    session: AsyncSession,
    org_id: int | None,
    **kwargs: Any,
) -> None:
    if org_id is None:
        return
    await record_llm_usage(session, org_id, **kwargs)


async def analyze_text(
    session: AsyncSession,
    *,
    text: str,
    urls: tuple[str, ...] = (),
    review_threshold: int = 40,
    block_threshold: int = 70,
    soft_preset: bool = False,
    custom_rules_text: str = "",
    rules_text: str = "",
    stop_words: list[str] | None = None,
    enabled_categories: set[str] | None = None,
    link_policy: dict[str, Any] | None = None,
    org_id: int | None = None,
    user_id: str | None = None,
    network_id: int | None = None,
    use_llm: bool = True,
    cache: Cache | None = None,
    lists: LinkLists | None = None,
    context: list[str] | None = None,
    chat_id: int | None = None,
    policy_version: int | None = None,
    metadata_findings: list[Finding] | None = None,
    metadata_summary: dict[str, Any] | None = None,
    dedup_id: str | None = None,
    deadline_at: float | None = None,
) -> AnalysisOutcome:
    started = time.perf_counter()
    if soft_preset:
        block_threshold = SOFT_BLOCK_THRESHOLD
    text = text[:MAX_TEXT_CHARS]
    custom_rules_text = custom_rules_text[:MAX_TEXT_CHARS]
    rules_text = rules_text[:MAX_TEXT_CHARS]
    settings = get_settings()
    if deadline_at is None:
        deadline_at = started + max(0.05, float(settings.check_deadline_seconds))
    cache = cache or get_cache()
    trace: dict[str, Any] = {"L0": {"normalized_empty": not bool(normalize_text(text))}}
    if not text.strip():
        verdict = aggregate([], review_threshold=review_threshold, block_threshold=block_threshold)
        record_layer("L0", verdict.action.value)
        return AnalysisOutcome(
            findings=[],
            verdict=verdict,
            layer="L0",
            explanation="Пустое сообщение",
            trace=trace,
            layers=["L0"],
            tokens_saved=50,
            latency_ms=0,
            llm_status="not_needed",
            llm_skipped=True,
        )

    extra_domains = await get_blacklist_values(
        session, org_id=org_id, network_id=network_id, kinds=("domain",)
    )
    extra_channels = await get_blacklist_values(
        session, org_id=org_id, network_id=network_id, kinds=("channel",)
    )
    l1 = analyze_l1(
        AnalysisInput(
            text=text,
            urls=urls,
            custom_rules_text=custom_rules_text,
            rules_text=rules_text,
            stop_words=stop_words or [],
        ),
        review_threshold=review_threshold,
        block_threshold=block_threshold,
        lists=lists or load_link_lists(),
        enabled_categories=enabled_categories,
        extra_deny_domains=extra_domains,
        extra_deny_channels=extra_channels,
        link_policy=link_policy,
    )
    assert l1.verdict is not None
    l1_findings = list(l1.findings)
    if metadata_findings:
        l1_findings.extend(metadata_findings)
        l1_verdict = aggregate(
            l1_findings,
            review_threshold=review_threshold,
            block_threshold=block_threshold,
        )
    else:
        l1_verdict = l1.verdict
    base_verdict = l1_verdict
    quiet = (
        soft_preset
        and bool(l1_findings)
        and all(f.rule_id == "tox_lexicon_solo" for f in l1_findings)
    )
    if soft_preset:
        base_verdict = _soft_verdict(base_verdict, quiet=quiet)
    try:
        tfidf_probability = round(float(tfidf_score_text(text)), 4)
    except Exception:
        tfidf_probability = 0.5
    trace["L1"] = {
        "findings": [as_dict(f) for f in l1_findings],
        "score": base_verdict.score,
        "action": base_verdict.action.value,
        "tfidf": tfidf_probability,
    }
    if metadata_summary:
        trace["L1"]["metadata"] = metadata_summary

    findings = list(l1_findings)
    final_verdict = base_verdict
    llm_deflected = False
    chosen_provider: str | None = None
    chosen_model: str | None = None
    chosen_tier: str | None = None
    chosen_prompt_version: str | None = None
    llm_used = False
    tokens_saved = 0
    explanation = ""
    layer = "L1"
    layers = ["L1"]
    if base_verdict.top is not None:
        explanation = base_verdict.top.explain or base_verdict.top.title

    requires_manual_review = False
    llm_status = "not_needed"
    llm_called = False
    llm_cached = False
    llm_skipped = False
    llm_failed = False
    llm_failure_reason: str | None = None
    prompt_tokens = 0
    completion_tokens = 0
    cost_micros = 0
    llm_attempted = False

    combined_rules = "\n".join(
        part for part in (custom_rules_text, rules_text) if part and part.strip()
    )
    borderline_low = max(15, int(review_threshold * 0.5))
    needs_llm = bool(
        use_llm
        and not quiet
        and not (soft_preset and base_verdict.action == VerdictAction.BLOCK)
        and (
            combined_rules.strip() != "" or (borderline_low <= base_verdict.score < block_threshold)
        )
    )
    judge_trace: dict[str, Any] = {
        "called": False,
        "used": False,
        "status": "not_needed",
    }
    if not needs_llm:
        llm_status = "not_needed"
        llm_skipped = True
        tokens_saved = _estimate_skipped_saved(text)
        await _record_usage(
            session,
            org_id,
            llm_skipped_calls=1,
            tokens_saved=tokens_saved,
        )
    else:
        llm_attempted = True
        config = await get_llm_config(session, org_id)
        ambiguous_band = bool(
            base_verdict.action is VerdictAction.REVIEW
            or review_threshold <= base_verdict.score < block_threshold
        )
        tier = "strong" if ambiguous_band else "fast"
        routed_config = config.for_tier(tier)
        chosen_provider = routed_config.provider
        chosen_model = routed_config.model
        chosen_tier = tier
        chosen_prompt_version = routed_config.prompt_version
        judge_trace = {
            "called": False,
            "used": False,
            "status": "not_needed",
            "tier": tier,
            "provider": routed_config.provider,
            "model": routed_config.model,
            "prompt_version": routed_config.prompt_version,
            "tfidf": tfidf_probability,
        }
        deflect = (
            not combined_rules.strip()
            and base_verdict.action is VerdictAction.ALLOW
            and tfidf_probability < float(settings.tfidf_deflect_threshold)
        )
        if not routed_config.enabled or not routed_config.api_key or org_id is None:
            llm_status = "disabled"
            llm_skipped = True
            tokens_saved = _estimate_skipped_saved(text)
            judge_trace.update({"status": "disabled"})
            await _record_usage(session, org_id, llm_skipped_calls=1, tokens_saved=tokens_saved)
        elif deflect:
            llm_status = "deflected"
            llm_deflected = True
            llm_skipped = True
            tokens_saved = _estimate_skipped_saved(text)
            judge_trace.update({"status": "deflected", "reason": "tfidf_safe"})
            await _record_usage(
                session,
                org_id,
                llm_skipped_calls=1,
                llm_deflected_calls=1,
                tokens_saved=tokens_saved,
            )
        else:
            budget_state = await get_budget_state(
                session,
                org_id,
                org_limit_micros=routed_config.daily_usd_limit_micros,
            )
            need_ledger = bool(dedup_id and org_id is not None)
            idempotency_key = ledger_key(org_id, dedup_id) if need_ledger and dedup_id else None
            existing_ledger = (
                await get_ledger_entry(session, idempotency_key) if idempotency_key else None
            )
            remaining = deadline_at - time.perf_counter()
            if (
                existing_ledger is not None
                and existing_ledger.status in {"ok", "cached"}
                and isinstance(existing_ledger.decision, dict)
            ):
                try:
                    ledger_decision = JudgeDecision.model_validate(existing_ledger.decision)
                except ValueError:
                    ledger_decision = None
                if ledger_decision is not None:
                    record_cache_hit("llm_ledger")
                    attempt = JudgeAttempt(
                        status="cached",
                        decision=ledger_decision,
                        called=False,
                        cached=True,
                        provider=routed_config.provider,
                        model=routed_config.model,
                        tier=tier,
                        prompt_version=routed_config.prompt_version,
                    )
                    judge_trace["dedup_ledger"] = True
                    judge_trace["called"] = False
                    judge_trace["status"] = "cached"
                    judge_trace["cached"] = True
                else:
                    attempt = JudgeAttempt(status="error", error="dedup ledger invalid")
            elif budget_state.exceeded:
                llm_status = "budget"
                llm_failure_reason = budget_state.reason or "budget_exceeded"
                llm_skipped = True
                tokens_saved = _estimate_skipped_saved(text)
                judge_trace.update(
                    {
                        "status": "budget",
                        "reason": llm_failure_reason,
                        "called": False,
                        "used": False,
                    }
                )
                await _record_usage(
                    session,
                    org_id,
                    llm_skipped_calls=1,
                    llm_limit_skips=1,
                    tokens_saved=tokens_saved,
                )
                requires_manual_review = base_verdict.action is not VerdictAction.BLOCK
                if base_verdict.action is VerdictAction.BLOCK:
                    final_verdict = base_verdict
                else:
                    low = max(0, min(100, review_threshold))
                    high = max(low, min(100, block_threshold - 1))
                    score = min(max(base_verdict.score, low), high)
                    final_verdict = Verdict(
                        score=score,
                        action=VerdictAction.REVIEW,
                        findings=tuple(base_verdict.findings),
                        categories=base_verdict.categories,
                        no_punish=base_verdict.no_punish,
                        forced=False,
                        top=base_verdict.top,
                    )
                    findings = list(base_verdict.findings)
                explanation = (
                    f"LLM-бюджет исчерпан ({llm_failure_reason}): "
                    "сообщение обработано L1 и оставлено для безопасной проверки"
                )
                attempt = None
            elif remaining <= float(settings.llm_min_deadline_seconds):
                llm_status = "deadline"
                llm_failure_reason = "deadline_exceeded"
                llm_skipped = True
                tokens_saved = _estimate_skipped_saved(text)
                judge_trace.update(
                    {"status": "deadline", "reason": "deadline_exceeded", "called": False}
                )
                await _record_usage(
                    session,
                    org_id,
                    llm_skipped_calls=1,
                    tokens_saved=tokens_saved,
                )
                requires_manual_review = base_verdict.action is VerdictAction.REVIEW
                final_verdict = base_verdict
                explanation = (
                    f"{explanation} (LLM пропущен: deadline_exceeded)".strip()
                    if explanation
                    else "LLM пропущен: deadline_exceeded"
                )
                attempt = None
            else:
                timeout_cap = max(0.05, min(routed_config.timeout_seconds, remaining))
                call_config = replace(routed_config, timeout_seconds=timeout_cap)
                usage = await get_daily_usage(session, org_id) if org_id is not None else None
                attempt = await judge_message_detailed(
                    text=text,
                    rules_text=combined_rules,
                    context=context or [],
                    config=call_config,
                    cache=cache,
                    org_id=org_id,
                    user_id=user_id,
                    chat_id=chat_id,
                    policy_version=policy_version,
                    used_calls=usage.used_calls if usage is not None else None,
                    used_tokens=usage.used_tokens if usage is not None else None,
                    tier=tier,
                )
            if attempt is not None:
                status = attempt.status
                judge_trace.update(
                    {
                        "called": attempt.called,
                        "used": False,
                        "status": status,
                    }
                )
                if attempt.cached:
                    judge_trace["cached"] = True
                if attempt.error:
                    judge_trace["error"] = attempt.error
                if status in {"ok", "cached"} and attempt.decision is not None:
                    decision: JudgeDecision = attempt.decision
                    llm_used = True
                    llm_status = status
                    llm_called = status == "ok"
                    llm_cached = status == "cached"
                    prompt_tokens = attempt.prompt_tokens
                    completion_tokens = attempt.completion_tokens
                    cost_micros = attempt.cost_micros
                    judge_trace.update(
                        {
                            "used": True,
                            "verdict": decision.verdict,
                            "risk_score": decision.risk_score,
                            "category": decision.category,
                            "explanation": decision.explanation,
                        }
                    )
                    tokens_saved = _estimate_cached_saved(text) if status == "cached" else 0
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
                        if soft_preset:
                            score = decision.risk_score
                        elif decision.verdict == "block":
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
                    layers = ["L1", "L2"]
                    layer = "L2"
                    if status == "ok":
                        await _record_usage(
                            session,
                            org_id,
                            llm_calls=1,
                            llm_prompt_tokens=prompt_tokens,
                            llm_completion_tokens=completion_tokens,
                            llm_cost_micros=cost_micros,
                        )
                        await record_llm_spend(
                            session,
                            org_id,
                            cost_micros=cost_micros,
                            is_byok=routed_config.is_byok,
                            prompt_tokens=prompt_tokens,
                            completion_tokens=completion_tokens,
                        )
                        if idempotency_key:
                            await record_ledger_entry(
                                session,
                                idempotency_key=idempotency_key,
                                org_id=org_id,
                                chat_id=chat_id,
                                provider=routed_config.provider,
                                model=routed_config.model,
                                tier=tier,
                                prompt_version=routed_config.prompt_version,
                                status="ok",
                                prompt_tokens=prompt_tokens,
                                completion_tokens=completion_tokens,
                                cost_micros=cost_micros,
                                is_byok=routed_config.is_byok,
                                decision=decision.model_dump(),
                            )
                    else:
                        await _record_usage(
                            session,
                            org_id,
                            llm_cached_calls=1,
                            tokens_saved=tokens_saved,
                        )
                        if idempotency_key and not judge_trace.get("dedup_ledger"):
                            await record_ledger_entry(
                                session,
                                idempotency_key=idempotency_key,
                                org_id=org_id,
                                chat_id=chat_id,
                                provider=routed_config.provider,
                                model=routed_config.model,
                                tier=tier,
                                prompt_version=routed_config.prompt_version,
                                status="cached",
                                prompt_tokens=0,
                                completion_tokens=0,
                                cost_micros=0,
                                is_byok=routed_config.is_byok,
                                decision=decision.model_dump(),
                            )
                elif status == "disabled":
                    llm_status = "disabled"
                    llm_skipped = True
                    tokens_saved = _estimate_skipped_saved(text)
                    await _record_usage(
                        session,
                        org_id,
                        llm_skipped_calls=1,
                        tokens_saved=tokens_saved,
                    )
                else:
                    llm_status = status
                    llm_failure_reason = attempt.error or status
                    is_limit = status in {"limit_calls", "limit_tokens", "limit_user"}
                    if is_limit:
                        llm_skipped = True
                        llm_failed = False
                        tokens_saved = _estimate_skipped_saved(text)
                        await _record_usage(
                            session,
                            org_id,
                            llm_skipped_calls=1,
                            llm_limit_skips=1,
                            tokens_saved=tokens_saved,
                        )
                    else:
                        llm_skipped = False
                        llm_failed = True
                        tokens_saved = 0
                        await _record_usage(session, org_id, llm_failed_calls=1)
                    requires_manual_review = True
                    low = max(0, min(100, review_threshold))
                    high = max(low, min(100, block_threshold - 1))
                    score = min(max(base_verdict.score, low), high)
                    final_verdict = Verdict(
                        score=score,
                        action=VerdictAction.REVIEW,
                        findings=tuple(base_verdict.findings),
                        categories=base_verdict.categories,
                        no_punish=base_verdict.no_punish,
                        forced=False,
                        top=base_verdict.top,
                    )
                    findings = list(base_verdict.findings)
                    explanation = (
                        f"LLM-судья недоступен ({status}): сообщение оставлено для ручной проверки"
                    )
    trace["L2"] = judge_trace
    trace["decision"] = {
        "verdict": final_verdict.action.value,
        "score": final_verdict.score,
        "categories": [c.value for c in final_verdict.categories],
        "reason_code": None,
    }
    reason_code = (
        final_verdict.top.rule_id if final_verdict.top is not None else f"layer.{layer.lower()}"
    )
    trace["decision"]["reason_code"] = reason_code

    latency_ms = int((time.perf_counter() - started) * 1000)
    if soft_preset:
        final_verdict = _soft_verdict(final_verdict, quiet=quiet)
        trace["moderation_preset"] = "soft"
        if quiet:
            trace["quiet_log"] = True
        # Auto mode otherwise treats every review as a sanction.
        requires_manual_review = final_verdict.action == VerdictAction.REVIEW
    record_layer(layer, final_verdict.action.value)
    return AnalysisOutcome(
        findings=findings,
        verdict=final_verdict,
        layer=layer,
        explanation=explanation,
        trace=trace,
        layers=layers,
        llm_used=llm_used,
        tokens_saved=tokens_saved,
        latency_ms=latency_ms,
        requires_manual_review=requires_manual_review,
        llm_status=llm_status,
        llm_called=llm_called,
        llm_cached=llm_cached,
        llm_skipped=llm_skipped,
        llm_failed=llm_failed,
        llm_failure_reason=llm_failure_reason,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cost_micros=cost_micros,
        llm_attempted=llm_attempted,
        reason_code=reason_code,
        llm_provider=chosen_provider,
        llm_model=chosen_model,
        llm_tier=chosen_tier,
        llm_prompt_version=chosen_prompt_version,
        llm_deflected=llm_deflected,
    )


async def check_request(
    session: AsyncSession,
    req: CheckRequest,
    *,
    org_id: int | None = None,
    user_id: str | None = None,
    review_threshold: int | None = None,
    block_threshold: int | None = None,
    soft_preset: bool = False,
    custom_rules_text: str | None = None,
    rules_text: str | None = None,
    stop_words: list[str] | None = None,
    link_policy: dict[str, Any] | None = None,
    chat_id: int | None = None,
    policy_version: int | None = None,
    context: list[str] | None = None,
    cache: Cache | None = None,
    metadata_findings: list[Finding] | None = None,
    metadata_summary: dict[str, Any] | None = None,
) -> CheckResponse:
    deadline_at = (
        time.perf_counter() + max(0.001, req.deadline_ms / 1000.0)
        if req.deadline_ms is not None
        else None
    )
    outcome = await analyze_text(
        session,
        text=req.text,
        urls=tuple(req.urls),
        review_threshold=review_threshold if review_threshold is not None else req.review_threshold,
        block_threshold=block_threshold if block_threshold is not None else req.block_threshold,
        soft_preset=soft_preset,
        custom_rules_text=custom_rules_text if custom_rules_text is not None else req.rules_text,
        rules_text=rules_text or "",
        stop_words=stop_words if stop_words is not None else req.stop_words,
        org_id=org_id,
        user_id=user_id,
        use_llm=req.use_llm,
        cache=cache,
        chat_id=chat_id,
        policy_version=policy_version,
        link_policy=link_policy,
        context=context,
        metadata_findings=metadata_findings,
        metadata_summary=metadata_summary,
        dedup_id=req.dedup_id,
        deadline_at=deadline_at,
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
        requires_manual_review=outcome.requires_manual_review,
        llm_called=outcome.llm_called,
        llm_cached=outcome.llm_cached,
        llm_skipped=outcome.llm_skipped,
        llm_failed=outcome.llm_failed,
        llm_failure_reason=outcome.llm_failure_reason,
        prompt_tokens=outcome.prompt_tokens,
        completion_tokens=outcome.completion_tokens,
        cost_micros=outcome.cost_micros,
        reason_code=outcome.reason_code,
        llm_tier=outcome.llm_tier,
        llm_provider=outcome.llm_provider,
        llm_model=outcome.llm_model,
        llm_prompt_version=outcome.llm_prompt_version,
        llm_deflected=outcome.llm_deflected,
    )
