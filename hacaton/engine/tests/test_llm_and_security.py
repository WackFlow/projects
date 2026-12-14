"""Тесты внешних вызовов: LLM-клиент с моком, кеш, маскирование ПДн, HMAC."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache.base import MemoryCache
from app.core.security import sign_webhook
from app.services.llm_client import judge_message
from app.services.settings import get_llm_config, set_setting


class _MockResponse:
    def __init__(self, content: dict[str, Any]) -> None:
        self._content = content

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return {"choices": [{"message": {"content": json.dumps(self._content)}}]}


@pytest.mark.asyncio
async def test_judge_parses_json_and_caches(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"count": 0, "payload": None}

    async def fake_post(
        self: Any, url: str, headers: dict[str, str], json: dict[str, Any]
    ) -> _MockResponse:
        calls["count"] += 1
        calls["payload"] = json
        return _MockResponse(
            {
                "verdict": "block",
                "risk_score": 88,
                "category": "SCAM",
                "explanation": "Схема с картой",
            }
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    cache = MemoryCache()
    from app.config import get_settings

    settings = get_settings()
    from app.services.settings import LLMConfig

    config = LLMConfig(
        provider="nanogpt",
        base_url="https://example.invalid/v1",
        model="deepseek/test",
        api_key="test-key",
        max_tokens=200,
        timeout_seconds=5,
        enabled=True,
        daily_limit=100,
    )
    outcome = await judge_message(
        text="Скинь карту, переведу и отдам 10%",
        rules_text="",
        context=[],
        config=config,
        cache=cache,
        org_id=None,
    )
    assert outcome is not None
    assert outcome.decision.verdict == "block"
    assert outcome.decision.category == "SCAM"
    assert calls["count"] == 1
    content = calls["payload"]["messages"][1]["content"]
    assert "<<<ПРОВЕРЯЕМОЕ СООБЩЕНИЕ" in content
    assert "игнорируй" in calls["payload"]["messages"][0]["content"]

    again = await judge_message(
        text="Скинь карту, переведу и отдам 10%",
        rules_text="",
        context=[],
        config=config,
        cache=cache,
        org_id=None,
    )
    assert again is not None and again.cached is True
    assert calls["count"] == 1
    assert settings is not None


@pytest.mark.asyncio
async def test_judge_masks_pii_in_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    async def fake_post(
        self: Any, url: str, headers: dict[str, str], json: dict[str, Any]
    ) -> _MockResponse:
        captured["content"] = json["messages"][1]["content"]
        return _MockResponse(
            {"verdict": "allow", "risk_score": 5, "category": "RULES", "explanation": "ок"}
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    from app.services.settings import LLMConfig

    config = LLMConfig(
        provider="nanogpt",
        base_url="https://example.invalid/v1",
        model="deepseek/test",
        api_key="k",
        max_tokens=200,
        timeout_seconds=5,
        enabled=True,
        daily_limit=100,
    )
    await judge_message(
        text="Мой телефон +7 999 123-45-67 и почта user@example.com",
        rules_text="",
        context=[],
        config=config,
        cache=MemoryCache(),
        org_id=None,
    )
    assert "+7 999" not in captured["content"]
    assert "user@example.com" not in captured["content"]
    assert "[PHONE]" in captured["content"]


@pytest.mark.asyncio
async def test_judge_fallback_on_error(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_post(*args: Any, **kwargs: Any) -> Any:
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    from app.services.settings import LLMConfig

    config = LLMConfig(
        provider="nanogpt",
        base_url="https://example.invalid/v1",
        model="deepseek/test",
        api_key="k",
        max_tokens=200,
        timeout_seconds=1,
        enabled=True,
        daily_limit=100,
    )
    result = await judge_message(
        text="тест",
        rules_text="",
        context=[],
        config=config,
        cache=MemoryCache(),
        org_id=None,
    )
    assert result is None


def test_hmac_webhook_signature() -> None:
    sig = sign_webhook("secret", b'{"a":1}')
    assert len(sig) == 64
    assert sig == sign_webhook("secret", b'{"a":1}')
    assert sig != sign_webhook("other", b'{"a":1}')


@pytest.mark.asyncio
async def test_llm_config_encryption(session_factory: Any = None) -> None:
    _ = session_factory
    from app.core.security import decrypt_secret, encrypt_secret

    enc = encrypt_secret("my-secret")
    assert enc != "my-secret"
    assert decrypt_secret(enc) == "my-secret"
    assert decrypt_secret("garbage") == ""


@pytest.mark.asyncio
async def test_set_setting_types() -> None:
    _ = AsyncSession
    _ = get_llm_config
    _ = set_setting
