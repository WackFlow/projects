"""Phase 4: LLM economics, routing, TF-IDF deflection, SimHash, metadata, appeals."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.cache.base import MemoryCache, get_cache
from app.config import get_settings
from app.core.security import encrypt_secret
from app.db import get_session_factory
from app.models.entities import (
    Chat,
    Incident,
    IncidentAppeal,
    LlmRequestLedger,
    LlmSpendDaily,
    PolicyVersion,
)
from app.pipeline.base import AnalysisInput, Category, Finding, Severity, VerdictAction, aggregate
from app.pipeline.tfidf_calibrated import ARTIFACT_PATH, score_text
from app.services.analysis_service import analyze_text
from app.services.llm_budget import get_budget_state, get_spend, utc_day
from app.services.llm_client import _build_user_content
from app.services.llm_gate import check_untrusted_prompt_handling, run_builtin_gate
from app.services.settings import set_setting
from app.services.simhash import assign_simhash_cluster, hamming_distance, simhash64
from tests.conftest import INTERNAL_HEADERS, approve_test_org, provision_groups

PASSWORD = "hard-pass-98765"


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


class _LLMMock:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.response: dict[str, Any] = {
            "verdict": "allow",
            "risk_score": 5,
            "category": "RULES",
            "explanation": "ok",
            "usage": {"prompt_tokens": 1000, "completion_tokens": 500},
        }
        self.status_code = 200

    async def handle(self, url: str, headers: Any, kwargs: Any) -> Any:
        payload = kwargs.get("json") or {}
        self.calls.append(
            {
                "url": str(url),
                "model": payload.get("model"),
                "headers": dict(headers or {}),
                "payload": payload,
            }
        )
        data = dict(self.response)
        usage = data.pop("usage", {"prompt_tokens": 100, "completion_tokens": 50})
        content = json.dumps(data, ensure_ascii=False)

        class _Response:
            status_code = 200

            def raise_for_status(self) -> None:
                return None

            def json(self) -> dict[str, Any]:
                return {
                    "usage": usage,
                    "choices": [{"message": {"content": content}}],
                }

        return _Response()


def _install_llm(monkeypatch: pytest.MonkeyPatch) -> _LLMMock:
    state = _LLMMock()
    original_post = httpx.AsyncClient.post

    async def fake_post(client: Any, url: str, headers: Any = None, **kwargs: Any) -> Any:
        if "llm.example.invalid" not in str(url):
            return await original_post(client, url, headers=headers, **kwargs)
        return await state.handle(url, headers, kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    return state


async def _register(client: AsyncClient, email: str, org_name: str) -> tuple[str, dict[str, Any]]:
    response = await client.post(
        "/api/panel/auth/register",
        json={"email": email, "password": PASSWORD, "name": org_name, "org_name": org_name},
    )
    assert response.status_code == 200, response.text
    data = response.json()
    await approve_test_org(int(data["org"]["id"]))
    return str(data["token"]), data


async def _api_key(client: AsyncClient, token: str) -> str:
    response = await client.post("/api/panel/api-keys", headers=_auth(token), json={"name": "p4"})
    assert response.status_code == 200, response.text
    return str(response.json()["api_key"])


async def _set_platform_costs(
    input_cost: int = 1_000_000, output_cost: int = 2_000_000, **extra: Any
) -> None:
    from app.services.settings import get_setting

    async with get_session_factory()() as session:
        data = await get_setting(session, "llm", {})
        data.update(
            {
                "input_cost_per_million_micros": input_cost,
                "output_cost_per_million_micros": output_cost,
                **extra,
            }
        )
        await set_setting(session, "llm", data)
        await session.commit()


async def _put_llm(client: AsyncClient, token: str, **overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "provider": "nanogpt",
        "base_url": "https://llm.example.invalid/v1",
        "model": "fast-model",
        "api_key": "fast-key",
        "max_tokens": 200,
        "timeout_seconds": 5,
        "enabled": True,
        "daily_limit": 100,
        "input_cost_per_million_micros": 1_000_000,
        "output_cost_per_million_micros": 2_000_000,
    }
    payload.update(overrides)
    response = await client.put("/api/panel/llm", headers=_auth(token), json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def _event(chat_ext: str, mid: str, text: str, **extra: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "type": "message",
        "platform": "telegram",
        "chat": {"external_id": chat_ext, "title": "Phase4 chat"},
        "user": {"id": "501", "username": "p4user"},
        "message": {"id": mid, "text": text},
    }
    payload.update(extra)
    return payload


async def _bootstrap(
    client: AsyncClient, email: str, org_name: str, chat_ext: str
) -> tuple[str, str, int, int]:
    token, data = await _register(client, email, org_name)
    org_id = int(data["org"]["id"])
    await provision_groups(org_id, chat_ext)
    key = await _api_key(client, token)
    first = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": key},
        json=_event(chat_ext, "init", "Доброе утро, друзья!"),
    )
    assert first.status_code == 200, first.text
    async with get_session_factory()() as session:
        chat = (
            await session.execute(
                select(Chat).where(Chat.org_id == org_id, Chat.external_id == chat_ext)
            )
        ).scalar_one()
    return token, key, org_id, chat.id


async def test_llm_budget_platform_byok_dedup_ledger_and_hard_stop(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _install_llm(monkeypatch)
    await _set_platform_costs(
        api_key_enc=encrypt_secret("platform-key"),
        provider="nanogpt",
        base_url="https://llm.example.invalid/v1",
        model="fast-model",
        daily_limit=100,
    )
    token, key, org_id, chat_id = await _bootstrap(
        client, "budget@example.com", "Budget Org", "-9001"
    )
    patch = await client.patch(
        f"/api/panel/chats/{chat_id}",
        headers=_auth(token),
        json={"settings": {"custom_rules_text": "Не обсуждать футбол"}},
    )
    assert patch.status_code == 200, patch.text
    await _put_llm(client, token, api_key="", daily_limit=100, daily_usd_limit_micros=0)
    disabled = await client.post(
        "/api/panel/playground/check",
        headers=_auth(token),
        json={"text": "Привет, как дела?", "chat_id": chat_id, "dedup_id": "dedup-1"},
    )
    assert disabled.status_code == 200 and not disabled.json()["llm_called"]
    assert disabled.json()["trace"]["L2"]["status"] == "disabled" and not state.calls
    await _put_llm(client, token, daily_limit=100)

    first = await client.post(
        "/api/panel/playground/check",
        headers=_auth(token),
        json={"text": "Привет, как дела?", "chat_id": chat_id, "dedup_id": "dedup-1"},
    )
    assert first.status_code == 200, first.text
    assert first.json()["llm_called"] is True
    assert first.json()["cost_micros"] == 2000
    assert len(state.calls) == 1
    second = await client.post(
        "/api/panel/playground/check",
        headers=_auth(token),
        json={"text": "Привет, как дела?", "chat_id": chat_id, "dedup_id": "dedup-1"},
    )
    assert second.status_code == 200, second.text
    assert second.json()["llm_called"] is False
    assert second.json()["llm_cached"] is True
    assert len(state.calls) == 1

    today = utc_day()
    async with get_session_factory()() as session:
        org_spend = await get_spend(session, scope_type="org", scope_id=org_id)
        global_spend = await get_spend(session, scope_type="global", scope_id=0)
        assert org_spend is not None and global_spend is not None
        assert org_spend.platform_cost_micros == 0
        assert org_spend.byok_cost_micros == 2000
        assert org_spend.requests == 1
        assert org_spend.day == today
        assert org_spend.total_cost_micros == global_spend.total_cost_micros == 2000
        ledger = (
            await session.execute(
                select(LlmRequestLedger).where(
                    LlmRequestLedger.org_id == org_id,
                    LlmRequestLedger.idempotency_key.is_not(None),
                )
            )
        ).scalar_one()
        assert ledger.decision is not None
        assert ledger.cost_micros == 2000

    # BYOK org key: charges are accounted separately from platform.
    await _put_llm(client, token, api_key="byok-key", daily_limit=100)
    byok = await client.post(
        "/api/panel/playground/check",
        headers=_auth(token),
        json={"text": "Другой вопрос по существу.", "chat_id": chat_id, "dedup_id": "dedup-2"},
    )
    assert byok.status_code == 200, byok.text
    assert byok.json()["llm_called"] is True
    assert state.calls[-1]["headers"]["Authorization"] == "Bearer byok-key"
    spend_resp = await client.get("/api/panel/llm/spend", headers=_auth(token))
    assert spend_resp.status_code == 200, spend_resp.text
    spend_data = spend_resp.json()
    assert spend_data["org"]["platform_cost_micros"] == 0
    assert spend_data["org"]["byok_cost_micros"] == 4000
    assert spend_data["org"]["total_cost_micros"] == 4000
    assert spend_data["global"]["platform_cost_micros"] == 0
    assert spend_data["global"]["byok_cost_micros"] == 4000

    # UTC daily reset: old day row must not affect today's tracking/hard stop.
    async with get_session_factory()() as session:
        rows = list((await session.execute(select(LlmSpendDaily))).scalars().all())
        for row in rows:
            row.day = "2000-01-01"
        await session.commit()
    reset_call = await client.post(
        "/api/panel/playground/check",
        headers=_auth(token),
        json={"text": "Третий вопрос.", "chat_id": chat_id, "dedup_id": "dedup-3"},
    )
    assert reset_call.status_code == 200 and reset_call.json()["llm_called"] is True
    async with get_session_factory()() as session:
        fresh_org = await get_spend(session, scope_type="org", scope_id=org_id)
        old = (
            (await session.execute(select(LlmSpendDaily).where(LlmSpendDaily.day == "2000-01-01")))
            .scalars()
            .first()
        )
        assert fresh_org is not None and fresh_org.total_cost_micros == 2000
        assert old is not None and old.total_cost_micros == 4000

    # Pre-I/O hard stop on global budget.
    settings = get_settings()
    monkeypatch.setattr(settings, "ai_budget_usd", 0.000001)
    calls_before = len(state.calls)
    stopped = await client.post(
        "/api/panel/playground/check",
        headers=_auth(token),
        json={"text": "Четвёртый вопрос.", "chat_id": chat_id, "dedup_id": "dedup-4"},
    )
    assert stopped.status_code == 200, stopped.text
    stopped_data = stopped.json()
    assert stopped_data["llm_called"] is False
    assert stopped_data["llm_skipped"] is True
    assert stopped_data["requires_manual_review"] is True
    assert stopped_data["trace"]["L2"]["status"] == "budget"
    assert stopped_data["llm_failure_reason"] == "global_budget_exceeded"
    assert len(state.calls) == calls_before

    # Org USD limit separately enforced.
    monkeypatch.setattr(settings, "ai_budget_usd", 5.0)
    await _put_llm(client, token, daily_limit=100, daily_usd_limit_micros=1)
    org_stopped = await client.post(
        "/api/panel/playground/check",
        headers=_auth(token),
        json={"text": "Пятый вопрос.", "chat_id": chat_id, "dedup_id": "dedup-5"},
    )
    assert org_stopped.status_code == 200
    assert org_stopped.json()["llm_failure_reason"] == "org_budget_exceeded"
    assert len(state.calls) == calls_before
    async with get_session_factory()() as session:
        budget = await get_budget_state(session, org_id, org_limit_micros=1)
        assert budget.exceeded and budget.reason == "org_budget_exceeded"
    _ = key


async def test_fast_strong_routing_cache_isolation_and_incident_llm_metadata(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _install_llm(monkeypatch)
    await _set_platform_costs()
    token, key, org_id, chat_id = await _bootstrap(
        client, "routing@example.com", "Routing Org", "-9002"
    )
    patch = await client.patch(
        f"/api/panel/chats/{chat_id}",
        headers=_auth(token),
        json={"settings": {"custom_rules_text": "Не обсуждать футбол"}},
    )
    assert patch.status_code == 200
    await _put_llm(
        client,
        token,
        model="fast-model",
        strong_provider="strong-provider",
        strong_base_url="https://llm.example.invalid/strong/v1",
        strong_model="strong-model",
        strong_api_key="strong-key",
        strong_input_cost_per_million_micros=3_000_000,
        strong_output_cost_per_million_micros=4_000_000,
        prompt_version="judge-v2",
        daily_limit=100,
    )
    # Ambiguous band (score >= review_threshold) routes to STRONG with secondary provider.
    strong = await client.post(
        "/api/panel/playground/check",
        headers=_auth(token),
        json={
            "text": "Привет, как дела?",
            "rules_text": "Не обсуждать футбол",
            "review_threshold": 0,
            "block_threshold": 100,
        },
    )
    assert strong.status_code == 200, strong.text
    strong_data = strong.json()
    assert strong_data["llm_called"] is True
    assert strong_data["llm_tier"] == "strong"
    assert strong_data["llm_provider"] == "strong-provider"
    assert strong_data["llm_model"] == "strong-model"
    assert strong_data["llm_prompt_version"] == "judge-v2"
    assert state.calls[-1]["model"] == "strong-model"
    assert state.calls[-1]["headers"]["Authorization"] == "Bearer strong-key"
    assert "/strong/v1/chat/completions" in state.calls[-1]["url"]
    # Costs use strong model prices: 1000*3 + 500*4 = 5000 micros.
    assert strong_data["cost_micros"] == 5000

    fast = await client.post(
        "/api/panel/playground/check",
        headers=_auth(token),
        json={"text": "Ещё один обычный текст.", "rules_text": "Не обсуждать футбол"},
    )
    assert fast.status_code == 200, fast.text
    assert fast.json()["llm_tier"] == "fast"
    assert fast.json()["llm_model"] == "fast-model"
    assert state.calls[-1]["model"] == "fast-model"

    # Incident from LLM path records prompt version/model/tokens/cost/reason_code.
    state.response = {
        "verdict": "block",
        "risk_score": 92,
        "category": "SPAM",
        "explanation": "Нарушение правил",
        "usage": {"prompt_tokens": 100, "completion_tokens": 20},
    }
    ingested = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": key},
        json=_event("-9002", "llm-incident", "Обсуждаем футбол и рекламу"),
    )
    assert ingested.status_code == 200, ingested.text
    incident_id = ingested.json()["incident_id"]
    assert incident_id
    async with get_session_factory()() as session:
        incident = await session.get(Incident, int(incident_id))
        assert incident is not None
        assert incident.llm_model == "fast-model"
        assert incident.llm_prompt_version == "judge-v2"
        assert incident.llm_prompt_tokens == 100
        assert incident.llm_completion_tokens == 20
        assert incident.llm_cost_micros > 0
        assert incident.reason_code
    audit = await client.get("/api/panel/audit", headers=_auth(token))
    llm_updates = [item for item in audit.json()["items"] if item["action"] == "llm.update"]
    assert any(item["details"].get("prompt_version") == "judge-v2" for item in llm_updates)

    # Cache key isolation by org/chat/policy/context/model.
    from app.services.llm_client import _cache_key
    from app.services.settings import LLMConfig

    cfg = LLMConfig(
        provider="nanogpt",
        base_url="https://llm.example.invalid/v1",
        model="m",
        api_key="k",
        max_tokens=200,
        timeout_seconds=5,
        enabled=True,
        daily_limit=100,
    )
    base_key = _cache_key(
        cfg, "text", "rules", org_id=1, chat_id=1, policy_version=1, context=["a"]
    )
    assert base_key != _cache_key(
        cfg, "text", "rules", org_id=2, chat_id=1, policy_version=1, context=["a"]
    )
    assert base_key != _cache_key(
        cfg, "text", "rules", org_id=1, chat_id=2, policy_version=1, context=["a"]
    )
    assert base_key != _cache_key(
        cfg, "text", "rules", org_id=1, chat_id=1, policy_version=2, context=["a"]
    )
    assert base_key != _cache_key(
        cfg, "text", "rules", org_id=1, chat_id=1, policy_version=1, context=["b"]
    )
    from dataclasses import replace

    assert base_key != _cache_key(
        replace(cfg, model="x"),
        "text",
        "rules",
        org_id=1,
        chat_id=1,
        policy_version=1,
        context=["a"],
    )

    presets = await client.get("/api/panel/llm/presets", headers=_auth(token))
    assert presets.status_code == 200
    preset_ids = {item["id"] for item in presets.json()["items"]}
    assert {"ollama", "vllm", "openai"}.issubset(preset_ids)
    _ = org_id


async def test_tfidf_artifact_and_deflection_measurement(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert ARTIFACT_PATH.exists()
    artifact = json.loads(ARTIFACT_PATH.read_text(encoding="utf-8"))
    assert artifact["weights"]
    malicious = score_text("Вступай по ссылке https://t.me/joinchat/AAAAAEhxYz9kQ1wXyZ")
    benign = score_text("Привет, как дела?")
    assert malicious > benign

    # Deterministic deflection from L2 when calibrated safe and no custom rules.
    from app.services import analysis_service

    def fake_analyze_l1(message: AnalysisInput, **kwargs: Any) -> Any:
        _ = (message, kwargs)
        finding = Finding(
            rule_id="test.borderline",
            title="Borderline",
            category=Category.SPAM,
            severity=Severity.LOW,
            score=25,
            detector="test",
            explain="borderline",
        )
        verdict = aggregate([finding], review_threshold=40, block_threshold=70)
        from types import SimpleNamespace

        return SimpleNamespace(findings=[finding], verdict=verdict)

    from app.pipeline import analyzer as analyzer_module

    monkeypatch.setattr(analysis_service, "analyze_l1", fake_analyze_l1)
    monkeypatch.setattr(analyzer_module, "analyze_l1", fake_analyze_l1)
    monkeypatch.setattr(analysis_service, "tfidf_score_text", lambda text: 0.1)
    state = _install_llm(monkeypatch)
    token, _key, org_id, _chat_id = await _bootstrap(
        client, "deflect@example.com", "Deflect Org", "-9003"
    )
    await _put_llm(client, token, daily_limit=100)
    async with get_session_factory()() as session:
        outcome = await analyze_text(
            session,
            text="Обычное безобидное сообщение",
            org_id=org_id,
            use_llm=True,
            cache=get_cache(),
        )
        await session.commit()
    assert outcome.llm_deflected is True
    assert outcome.llm_status == "deflected"
    assert outcome.llm_called is False
    assert outcome.llm_skipped is True
    assert outcome.trace["L2"]["status"] == "deflected"
    assert outcome.trace["L1"]["tfidf"] == 0.1
    assert len(state.calls) == 0
    _ = VerdictAction


async def test_simhash_cluster_window_and_radius(monkeypatch: pytest.MonkeyPatch) -> None:
    cache = MemoryCache()
    text_a = "Служба безопасности банка просит сообщить код из СМС"
    text_b = "Служба безопасности банка просит сообщать код из СМС"
    distance = hamming_distance(simhash64(text_a), simhash64(text_b))
    assert distance <= 25
    first = await assign_simhash_cluster(
        cache, text=text_a, org_id=1, now=datetime(2026, 1, 1, 12, tzinfo=UTC)
    )
    assert first is not None and first.matched is False
    second = await assign_simhash_cluster(
        cache,
        text=text_a,
        org_id=1,
        now=datetime(2026, 1, 1, 12, 5, tzinfo=UTC),
    )
    assert second is not None and second.matched is True
    assert second.cluster_id == first.cluster_id
    other_org = await assign_simhash_cluster(
        cache, text=text_a, org_id=2, now=datetime(2026, 1, 1, 12, 6, tzinfo=UTC)
    )
    assert other_org is not None and other_org.matched is False
    assert other_org.cluster_id != first.cluster_id
    monkeypatch.setattr(get_settings(), "simhash_window_seconds", 60)
    later = await assign_simhash_cluster(
        cache, text=text_a, org_id=1, now=datetime(2026, 1, 1, 13, 0, tzinfo=UTC)
    )
    assert later is not None and later.matched is False
    monkeypatch.setattr(get_settings(), "simhash_hamming_radius", 0)
    cache2 = MemoryCache()
    base = await assign_simhash_cluster(
        cache2, text=text_a, org_id=1, network_id=5, now=datetime(2026, 1, 1, tzinfo=UTC)
    )
    close = await assign_simhash_cluster(
        cache2, text=text_b, org_id=1, network_id=5, now=datetime(2026, 1, 1, 0, 1, tzinfo=UTC)
    )
    assert base is not None and close is not None
    assert close.matched is False and close.cluster_id != base.cluster_id


async def test_simhash_cluster_in_incidents_and_stats(client: AsyncClient) -> None:
    token, _key, org_id, chat_id = await _bootstrap(
        client, "cluster@example.com", "Cluster Org", "-9004"
    )
    patch = await client.patch(
        f"/api/panel/chats/{chat_id}",
        headers=_auth(token),
        json={"settings": {"custom_rules_text": "Не обсуждать футбол"}},
    )
    assert patch.status_code == 200
    text = "Обсуждаем футбол сегодня вечером"
    key = await _api_key(client, token)
    first = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": key},
        json=_event("-9004", "c1", text),
    )
    assert first.status_code == 200, first.text
    second = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": key},
        json=_event("-9004", "c2", text),
    )
    assert second.status_code == 200, second.text
    assert first.json()["cluster_id"]
    assert second.json()["cluster_id"] == first.json()["cluster_id"]
    assert first.json()["simhash"] == second.json()["simhash"]
    incidents = await client.get("/api/panel/incidents", headers=_auth(token))
    items = incidents.json()["items"]
    assert len(items) >= 2
    assert all(item["cluster_id"] for item in items)
    stats = await client.get("/api/panel/stats", headers=_auth(token))
    assert stats.status_code == 200
    assert stats.json()["clusters_total"] >= 1
    _ = org_id


async def test_attachment_and_metadata_inspection(client: AsyncClient) -> None:
    token, _key, org_id, _chat_id = await _bootstrap(
        client, "meta@example.com", "Meta Org", "-9005"
    )
    key = await _api_key(client, token)
    event = _event(
        "-9005",
        "exe-1",
        "Откройте счёт во вложении",
        message={
            "id": "exe-1",
            "text": "Откройте счёт во вложении",
            "attachments": [
                {
                    "file_name": "schet.exe",
                    "mime_type": "application/x-msdownload",
                    "caption": "Счёт",
                }
            ],
            "sender_chat": "channel:fake",
            "topic_name": "Оплата",
            "forward_origin": "channel:security_bot",
        },
    )
    response = await client.post("/api/v1/ingest", headers={"X-API-Key": key}, json=event)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["verdict"] in {"block", "quarantine"}
    metadata = data["trace"]["L1"]["metadata"]
    assert metadata["attachments"][0]["file_name"] == "schet.exe"
    assert metadata["attachments"][0]["is_executable"] is True
    assert metadata["topic_name"] == "Оплата"
    assert metadata["forward_origin"] == "channel:security_bot"
    assert metadata["sender_chat"] == "channel:fake"
    async with get_session_factory()() as session:
        incident = await session.get(Incident, int(data["incident_id"]))
        assert incident is not None
        assert incident.meta_json["metadata"]["attachments"][0]["is_executable"] is True
        assert incident.reason_code == "meta.executable_attachment"
    _ = org_id


async def test_policy_simulator_appeals_feedback_reason_codes_and_sla(
    client: AsyncClient,
) -> None:
    token, _key, org_id, chat_id = await _bootstrap(
        client, "governance@example.com", "Governance Org", "-9006"
    )
    other_token, other_data = await _register(client, "governance2@example.com", "Governance Other")
    other_org = int(other_data["org"]["id"])
    async with get_session_factory()() as session:
        version = PolicyVersion(
            org_id=org_id,
            chat_id=chat_id,
            version=90,
            config={
                "review_threshold": 40,
                "block_threshold": 70,
                "custom_rules_text": "Не обсуждать футбол",
                "stop_words": ["секрет"],
            },
        )
        session.add(version)
        await session.commit()
        version_id = version.id

    sim = await client.post(
        "/api/panel/playground/simulate",
        headers=_auth(token),
        json={
            "texts": ["Служба безопасности банка: сообщите код из СМС", "Доброе утро"],
            "chat_id": chat_id,
            "policy_version_id": version_id,
        },
    )
    assert sim.status_code == 200, sim.text
    results = sim.json()["results"]
    assert len(results) == 2
    assert results[0]["verdict"] == "block"
    assert results[0]["reason_code"]
    assert results[1]["verdict"] == "allow"
    denied = await client.post(
        "/api/panel/playground/simulate",
        headers=_auth(other_token),
        json={"texts": ["x"], "chat_id": chat_id, "policy_version_id": version_id},
    )
    assert denied.status_code == 404

    # Create incident then appeal/feedback with SLA tracking.
    key = await _api_key(client, token)
    ingested = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": key},
        json=_event("-9006", "gov-1", "Служба безопасности банка: сообщите код из СМС"),
    )
    assert ingested.status_code == 200, ingested.text
    incident_id = int(ingested.json()["incident_id"])
    assert ingested.json()["reason_code"]
    appeal = await client.post(
        f"/api/panel/incidents/{incident_id}/appeal",
        headers=_auth(token),
        json={"reason": "Это ложное срабатывание"},
    )
    assert appeal.status_code == 200, appeal.text
    appeal_data = appeal.json()
    assert appeal_data["sla_due_at"] is not None
    assert appeal_data["status"] == "open"
    async with get_session_factory()() as session:
        row = await session.get(IncidentAppeal, appeal_data["id"])
        assert row is not None
        row.sla_due_at = datetime.now(UTC) - timedelta(hours=1)
        await session.commit()
    listed = await client.get("/api/panel/appeals", headers=_auth(token))
    assert listed.status_code == 200
    item = next(item for item in listed.json()["items"] if item["id"] == appeal_data["id"])
    assert item["overdue"] is True
    resolved = await client.patch(
        f"/api/panel/appeals/{appeal_data['id']}",
        headers=_auth(token),
        json={"status": "resolved"},
    )
    assert resolved.status_code == 200 and resolved.json()["status"] == "resolved"
    feedback = await client.post(
        f"/api/panel/incidents/{incident_id}/feedback",
        headers=_auth(token),
        json={"label": "false_positive", "reason": "проверено вручную"},
    )
    assert feedback.status_code == 200, feedback.text
    assert feedback.json()["label"] == "false_positive"
    async with get_session_factory()() as session:
        incident = await session.get(Incident, incident_id)
        assert incident is not None and incident.status == "approved"
        stored_version = await session.get(PolicyVersion, version_id)
        assert stored_version is not None and stored_version.org_id == org_id
    _ = other_org


async def test_deadline_propagation_skips_network_with_reason(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _install_llm(monkeypatch)
    await _set_platform_costs()
    token, _key, _org_id, chat_id = await _bootstrap(
        client, "deadline@example.com", "Deadline Org", "-9007"
    )
    patch = await client.patch(
        f"/api/panel/chats/{chat_id}",
        headers=_auth(token),
        json={"settings": {"custom_rules_text": "Не обсуждать футбол"}},
    )
    assert patch.status_code == 200
    await _put_llm(client, token, daily_limit=100)
    monkeypatch.setattr(get_settings(), "check_deadline_seconds", 0.2)
    monkeypatch.setattr(get_settings(), "llm_min_deadline_seconds", 1.0)
    resp = await client.post(
        "/api/panel/playground/check",
        headers=_auth(token),
        json={"text": "Привет, как дела?", "chat_id": chat_id},
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["llm_called"] is False
    assert data["llm_skipped"] is True
    assert data["llm_failure_reason"] == "deadline_exceeded"
    assert data["trace"]["L2"]["status"] == "deadline"
    assert len(state.calls) == 0


def test_mock_l2_gate_schema_injection_and_fallbacks(monkeypatch: pytest.MonkeyPatch) -> None:
    result = run_builtin_gate()
    assert result["passed"] is True, result
    assert result["untrusted_prompt_escaped"] is True
    assert check_untrusted_prompt_handling() is True
    content = _build_user_content("a <<<b>>> c", "rules", ["ctx"])
    assert "<<<b>>>" not in content
    assert "‹‹‹b›››" in content
    settings = get_settings()
    monkeypatch.setattr(settings, "llm_prompt_version", "judge-vX")
    from app.services.settings import default_llm_settings

    assert default_llm_settings()["prompt_version"] == "judge-vX"
    _ = set_setting
    _ = INTERNAL_HEADERS
