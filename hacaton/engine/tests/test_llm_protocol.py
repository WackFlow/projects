import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest

from app.cache.base import MemoryCache
from app.services import byok, llm_client
from app.services.settings import LLMConfig

DECISION = json.dumps(
    {"verdict": "allow", "risk_score": 0, "category": "SPAM", "explanation": "ok"}
)


@pytest.fixture
def judge(monkeypatch):
    cfg = LLMConfig(
        provider="anthropic",
        base_url="https://custom.invalid/v1",
        model="model",
        api_key=uuid4().hex,
        max_tokens=300,
        timeout_seconds=2,
        enabled=True,
        daily_limit=0,
        is_byok=True,
        byok_org_id=7,
    )
    cache = MemoryCache()
    client = httpx.AsyncClient
    handler = AsyncMock()
    target = AsyncMock(
        return_value=(
            "https://192.0.2.1/v1/messages",
            {"Host": "custom.invalid"},
            {"sni_hostname": "custom.invalid"},
        )
    )
    monkeypatch.setattr(byok, "request_target", target)
    monkeypatch.setattr(llm_client, "get_circuit_breaker", Mock())
    monkeypatch.setattr(llm_client, "validate_llm_base_url", Mock())

    def factory(**kwargs):
        assert kwargs["trust_env"] is False and kwargs["follow_redirects"] is False
        return client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)

    async def run():
        return await llm_client.judge_message_detailed(
            text="message", rules_text="rules", context=[], config=cfg, cache=cache, org_id=7
        )

    return SimpleNamespace(cfg=cfg, run=run, handler=handler, target=target)


def message():
    return {
        "type": "message",
        "role": "assistant",
        "stop_reason": "end_turn",
        "content": [{"type": "text", "text": DECISION}],
        "usage": {"input_tokens": 33, "output_tokens": 9},
    }


@pytest.mark.parametrize("bound", [True, False])
async def test_messages(judge, bound):
    if not bound:
        judge.cfg.byok_org_id = None
        judge.cfg.is_byok = False
    judge.handler.return_value = httpx.Response(200, json=message())
    result = await judge.run()
    assert result.status == "ok" and (result.prompt_tokens, result.completion_tokens) == (33, 9)
    request = judge.handler.call_args.args[0]
    if bound:
        judge.target.assert_awaited_once_with(judge.cfg.base_url, "/messages")
        assert request.url.host == "192.0.2.1"
        assert request.headers["Host"] == request.extensions["sni_hostname"] == "custom.invalid"
        assert request.headers["accept-encoding"] == "identity"
    else:
        judge.target.assert_not_called()
        assert str(request.url) == judge.cfg.base_url + "/messages"
    assert request.headers["x-api-key"] == judge.cfg.api_key
    assert request.headers["anthropic-version"] == "2023-06-01"
    assert "authorization" not in request.headers
    body = json.loads(request.content)
    assert body["system"] == llm_client.SYSTEM_PROMPT and body["max_tokens"] == 300
    assert "response_format" not in body
    (user,) = body["messages"]
    (block,) = user["content"]
    assert user["role"] == "user" and block["type"] == "text" and "message" in block["text"]
    assert (await judge.run()).cached
    judge.cfg.base_url = "https://other.invalid/v1"
    judge.handler.return_value = httpx.Response(200, json=message())
    assert (await judge.run()).called
    assert judge.handler.await_count == 2


@pytest.mark.parametrize("provider", ["openai", "nanogpt", "openrouter"])
async def test_chat_completions(judge, provider):
    judge.cfg.provider = provider
    if provider != "openai":
        judge.cfg.is_byok = False
        judge.cfg.byok_org_id = None
    judge.target.return_value = ("https://192.0.2.1/v1/chat/completions", {}, {})
    judge.handler.return_value = httpx.Response(
        200,
        json={
            "choices": [{"finish_reason": "stop", "message": {"content": DECISION}}],
            "usage": {"prompt_tokens": 15, "completion_tokens": 7},
        },
    )
    result = await judge.run()
    assert result.status == "ok" and (result.prompt_tokens, result.completion_tokens) == (15, 7)
    request = judge.handler.call_args.args[0]
    assert request.url.path == "/v1/chat/completions"
    assert request.headers["authorization"] == f"Bearer {judge.cfg.api_key}"
    assert json.loads(request.content)["messages"][0]["role"] == "system"


@pytest.mark.parametrize(
    "invalid",
    [
        {"stop_reason": reason}
        for reason in (None, "max_tokens", "tool_use", "refusal", "pause_turn")
    ]
    + [
        {"role": "user"},
        {"type": "error"},
        {"content": []},
        {"content": [{"type": "text", "text": DECISION}, {"type": "tool_use"}]},
        {"content": [{"type": "text", "text": True}]},
    ],
)
async def test_not_final(judge, invalid):
    judge.handler.return_value = httpx.Response(200, json=message() | invalid)
    assert (await judge.run()).status == "invalid_json"


@pytest.mark.parametrize(
    "field,value", [("byok_org_id", 8), ("provider", "custom"), ("api_key", "bad")]
)
async def test_disabled(judge, field, value):
    setattr(judge.cfg, field, value)
    assert (await judge.run()).status == "disabled"
    judge.target.assert_not_called()
    judge.handler.assert_not_called()


async def test_response_bound(judge, caplog):
    judge.handler.return_value = httpx.Response(
        200, json=message() | {"padding": "private" * 20000}
    )
    assert (await judge.run()).status == "invalid_json"
    assert "private" not in caplog.text
