"""Offline integration contracts; no database, DNS or provider connections."""

import asyncio
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import HTTPException

from app.services import antivirus, byok, email_otp, llm_client, media_ai
from app.services.settings import LLMConfig

pytestmark = pytest.mark.asyncio


@pytest.fixture
def provider(monkeypatch):
    handler = AsyncMock()
    client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(handler), **kw)
    )
    for module in (byok, llm_client):
        monkeypatch.setattr(module, "validate_llm_base_url", Mock())
    monkeypatch.setattr(
        byok, "request_target", AsyncMock(return_value=("https://example.invalid/v1", {}, {}))
    )
    return handler


@pytest.mark.parametrize(
    "balance,expected",
    [(None, False), (True, False), ({}, False), ("NaN", False), ("0.25", True), (0, True)],
)
async def test_balance_contract(provider, balance, expected):
    provider.return_value = httpx.Response(200, json={"balance": balance})
    assert await byok.probe("nanogpt", "offline-test") is expected
    provider.assert_awaited_once()


async def test_probe_timeout(provider, caplog):
    provider.side_effect = httpx.ReadTimeout("private diagnostic")
    assert not await byok.probe("openai", "offline-test")
    provider.assert_awaited_once()
    assert "private diagnostic" not in caplog.text


@pytest.fixture
def config():
    return LLMConfig(
        provider="openai",
        base_url=byok.BASE_URLS["openai"],
        model="test",
        api_key="offline-test",
        max_tokens=100,
        timeout_seconds=1,
        enabled=True,
        daily_limit=0,
        byok_org_id=1,
        is_byok=True,
        stt_model="speech",
        vision_model="vision",
    )


@pytest.mark.parametrize("case", ["deadline", "unavailable", "refusal", "error"])
async def test_judge_failure(monkeypatch, config, provider, case):
    breaker = Mock()
    monkeypatch.setattr(llm_client, "get_circuit_breaker", lambda *a, **kw: breaker)
    cache = Mock(get=AsyncMock(return_value=None), incr=AsyncMock(return_value=1))
    cache.scope.return_value = cache
    if case == "deadline":
        config.timeout_seconds = 0.2

        async def stalled(request):
            await asyncio.Event().wait()

        provider.side_effect = stalled
        expected = "timeout", "timeout"
    elif case == "unavailable":
        provider.return_value = httpx.Response(503, text="private diagnostic")
        expected = "http_error", "http 503"
    else:
        message = {"content": "{}"}
        body: dict[str, object] = {"choices": [{"message": message}]}
        if case == "refusal":
            message["refusal"] = "private diagnostic"
        else:
            body["error"] = {"message": "private diagnostic"}
        provider.return_value = httpx.Response(200, json=body)
        expected = "invalid_json", "missing content"
    attempt = await asyncio.wait_for(
        llm_client.judge_message_detailed(
            text="test", rules_text="", context=[], config=config, cache=cache, org_id=1
        ),
        timeout=2,
    )
    assert (attempt.status, attempt.error) == expected
    assert attempt.called and attempt.decision is None
    breaker.record_failure.assert_called_once()
    cache.set.assert_not_called()


@pytest.mark.parametrize("code,expected", [("NotFoundError", False), ("Unavailable", None)])
async def test_antivirus_not_found_contract(provider, code, expected):
    provider.return_value = httpx.Response(404, json={"error": {"code": code}})
    assert await antivirus._lookup("VirusTotal", "a" * 64, "offline-test") is expected


@pytest.mark.parametrize("case", ["timeout", "malformed", "unavailable"])
async def test_antivirus_failure_not_cached(monkeypatch, provider, case):
    cache = AsyncMock()
    cache.get.return_value = None
    cache.incr.return_value = 1
    session = AsyncMock()
    session.scalar.return_value = None
    monkeypatch.setattr(antivirus, "get_cache", lambda: cache)
    monkeypatch.setattr(antivirus, "verification_mode", lambda: False)
    if case == "timeout":
        provider.side_effect = httpx.ReadTimeout("private diagnostic")
    else:
        provider.return_value = httpx.Response(503 if case == "unavailable" else 404, text="oops")
    assert await antivirus._check(session, 1, "VirusTotal", "a" * 64, "offline-test") is None
    provider.assert_awaited_once()
    cache.set.assert_not_awaited()
    session.execute.assert_not_awaited()


@pytest.mark.parametrize("case", ["timeout", "malformed", "unavailable"])
async def test_media_unavailable(monkeypatch, config, provider, case, caplog):
    monkeypatch.setattr(media_ai, "get_llm_config", AsyncMock(return_value=config))
    org = Mock(id=1, is_demo=False, status="approved", llm_enabled=True)
    if case == "timeout":
        provider.side_effect = httpx.ReadTimeout("private diagnostic")
    else:
        provider.return_value = httpx.Response(
            503 if case == "unavailable" else 200, text="private diagnostic"
        )
    assert await media_ai.transcribe(Mock(), org, b"OggS") is None
    assert await media_ai.inspect_image(Mock(), org, b"\xff\xd8\xff") is None
    assert provider.await_count == 2
    assert "private diagnostic" not in caplog.text


@pytest.mark.parametrize("failure", [TimeoutError, email_otp.smtplib.SMTPServerDisconnected])
async def test_smtp_failure_is_generic(monkeypatch, failure):
    session = Mock(scalar=AsyncMock(return_value=Mock(id=1)), get=AsyncMock(return_value=None))
    monkeypatch.setattr(email_otp, "hash_password", Mock(return_value="dummy"))
    send = Mock(side_effect=failure("private diagnostic"))
    monkeypatch.setattr(email_otp, "send_mail", send)
    with pytest.raises(HTTPException) as caught:
        await email_otp.issue(session, "test@example.invalid", "reset")
    send.assert_called_once()
    assert caught.value.status_code == 503
    assert caught.value.detail == "Не удалось отправить письмо. Попробуйте позже"
    assert caught.value.__suppress_context__
