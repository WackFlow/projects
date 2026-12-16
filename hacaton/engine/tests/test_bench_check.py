"""Pure benchmark contract checks; no application, database or HTTP server."""

import httpx
import pytest

from scripts import bench_check as bench


def test_same_mix_stateless_checks_and_exact_redeliveries() -> None:
    events = bench._events("sample", [str(i) for i in range(8)])
    assert len(events) == 1000
    by_id = {e["update_id"]: e for e in events}
    assert len(by_id) == 860
    assert sum(bool(e["message"].get("urls")) for e in events) == 250
    for event in events:
        assert event == by_id[event["update_id"]]
        check = bench._check(event)
        assert check["text"] == event["message"]["text"]
        assert check["use_llm"] is False
        assert not {"chat_id", "dedup_id", "org_id", "update_id"}.intersection(check)


def test_isolated_settings_and_quota_headroom(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("DATABASE_URL", "PGPASSWORD", "HTTPS_PROXY", "LLM_API_KEY", "REDIS_URL"):
        monkeypatch.setenv(name, "ignored")
    env = bench._environment()
    assert "ignored" not in env.values()
    assert env["HACATON_VERIFICATION"] == "1"
    assert env["DATABASE_URL"] == "postgresql+asyncpg://postgres@127.0.0.1:5432/chat_shield_verify"
    assert env["LLM_PROVIDER"] == "disabled"
    for key in (
        "RATE_LIMIT_ANONYMOUS_PER_MINUTE",
        "ANONYMOUS_CHECK_PER_IP_DAILY_LIMIT",
        "ANONYMOUS_CHECK_GLOBAL_DAILY_LIMIT",
    ):
        assert int(env[key]) > sum(bench.MIX.values()) + bench.WARMUP


@pytest.mark.parametrize("status", [201, 302, 429, 503])
def test_only_http_200_allowed(status: int) -> None:
    with pytest.raises(RuntimeError, match=f"HTTP {status}"):
        bench._result(httpx.Response(status), bench.CHECK)


def test_response_shapes_and_model_guard() -> None:
    data = {"llm_called": False, "llm_used": False, "cost_micros": 0}
    check = httpx.Response(200, json={**data, "layers": ["L1"]})
    replay = httpx.Response(200, json={**data, "layer": "L0"})
    assert bench._result(check, bench.CHECK)["layer"] == "L1"
    assert bench._result(replay, bench.EVENT)["layer"] == "L0"
    with pytest.raises(RuntimeError, match="LLM"):
        bench._result(httpx.Response(200, json={**data, "llm_called": True}), bench.EVENT)


def test_persistence_requires_exact_committed_incident_outbox_pairs() -> None:
    bench._validate(860, 860, {1, 2}, [1, 2], [2, 1])
    with pytest.raises(RuntimeError, match="ingress_receipts"):
        bench._validate(860, 861, {1}, [1], [1])
    with pytest.raises(RuntimeError, match="webhook_deliveries"):
        bench._validate(860, 860, set(), [], [])
    for pending in ([], [1, 1], [1, 3]):
        with pytest.raises(RuntimeError, match="webhook_deliveries"):
            bench._validate(860, 860, {1, 2}, [1, 2], pending)
