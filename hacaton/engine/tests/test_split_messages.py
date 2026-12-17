from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache.base import MemoryCache
from app.core.events import Event, EventResponse
from app.models.entities import Chat, ChatSettings
from app.pipeline.base import Verdict, VerdictAction
from app.services import analysis_service, ingress, settings, split_messages
from app.services import event_service as events
from app.services.split_messages import SplitWindow


async def test_window_protection_expiry_and_duplicate(monkeypatch: pytest.MonkeyPatch):
    cache = MemoryCache()
    clock = Mock(return_value=100)
    monkeypatch.setattr(split_messages, "time", SimpleNamespace(time=clock))

    async def load(mid: int, sender: str = "u", shadow: bool = False):
        return await SplitWindow.load(
            cache, sender_hash=sender, shadow=shadow, message_id=str(mid), text="a@example.org"
        )

    for i in range(6):
        await (await load(i)).save()
    window = await load(5)
    assert window.ids == ["1", "2", "3", "4", "5"]
    stored = await cache.get(window.key)
    assert isinstance(stored, str) and "example.org" not in stored
    assert (await load(6, "other")).ids == ["6"]
    assert (await load(6, shadow=True)).ids == ["6"]
    clock.return_value = 110
    await (await load(6)).save()
    clock.return_value = 115
    assert (await load(7)).ids == ["6", "7"]
    await window.clear()
    assert await cache.get(window.key) is None


@pytest.mark.parametrize("shadow", [True, False])
@pytest.mark.parametrize(
    ("parts", "form", "layer"),
    [
        (["ко", "до", "во", "ес", "лово"], "glued", "L1"),
        (["особая", "фраза"], "joined", "L1"),
        (["htt", "ps://localhost"], "glued", "L0"),
        (["часть", "вторая"], "joined", "L2"),
    ],
)
async def test_split_event(
    monkeypatch: pytest.MonkeyPatch, shadow: bool, parts: list[str], form: str, layer: str
):
    cache, context = MemoryCache(), MemoryCache()
    config = ChatSettings(
        review_threshold=40,
        block_threshold=70,
        custom_rules_text="",
        advanced={"delete_types": ["link"]},
        stop_words=["кодовоеслово", "особая фраза"],
        punishment_matrix=[{"strike": 1, "action": "delete"}],
    )
    chat = Chat(
        id=1,
        org_id=2,
        platform="telegram",
        external_id="-3",
        mode="auto",
        settings=config,
        shadow_mode=shadow,
    )
    session = AsyncMock(spec=AsyncSession)
    session.get.return_value = None
    monkeypatch.setattr(events, "get_context_cache", lambda: context)
    monkeypatch.setattr(settings, "get_brand_name", AsyncMock(return_value="test"))
    monkeypatch.setattr(events, "load_chat", AsyncMock(return_value=chat))
    for name in (
        "create_initial_policy_version",
        "_global_ban_scope",
        "_update_activity",
        "assign_simhash_cluster",
        "bump_daily_stat",
        "dispatch_webhooks",
        "set_tenant_context",
    ):
        monkeypatch.setattr(events, name, AsyncMock(return_value=None))
    monkeypatch.setattr(events, "_count_active_strikes", AsyncMock(return_value=0))
    for name in ("lock_chat", "claim", "finish"):
        monkeypatch.setattr(ingress, name, AsyncMock(return_value=None))
    monkeypatch.setattr(
        analysis_service, "get_blacklist_values", AsyncMock(return_value=frozenset())
    )
    monkeypatch.setattr(analysis_service, "_record_usage", AsyncMock())
    monkeypatch.setattr(analysis_service, "get_llm_config", AsyncMock(side_effect=AssertionError))
    journal = AsyncMock(return_value=(SimpleNamespace(id=42), False))
    monkeypatch.setattr(events, "_create_incident_once", journal)

    async def send(mid: int, text: str, user: str = "4"):
        event = Event.model_validate(
            {
                "type": "message",
                "update_id": mid,
                "chat": {"external_id": "-3"},
                "user": {"id": user},
                "message": {"id": str(mid), "text": text},
            }
        )
        return await events.handle_event(session, event, cache=cache)

    assert (await send(10, "ок", "5")).action == "allow"
    assert (await send(11, "ща", "5")).action == "allow"
    if layer != "L2":
        assert (await send(13, "ok" if layer == "L0" else "ок")).action == "allow"
    for idx, part in enumerate(parts[:-1], 1):
        assert (await send(idx, part)).action == "allow"
    journal.assert_not_awaited()
    if layer == "L2":
        judge = AsyncMock(side_effect=RuntimeError("retry"))
        monkeypatch.setattr(events, "analyze_text", judge)
        with pytest.raises(RuntimeError, match="retry"):
            await send(len(parts), parts[-1])
        judge.reset_mock()
        judge.side_effect = [
            analysis_service.AnalysisOutcome(),
            analysis_service.AnalysisOutcome(
                layer="L2", verdict=Verdict(score=95, action=VerdictAction.BLOCK)
            ),
            analysis_service.AnalysisOutcome(),
        ]
    result = await send(len(parts), parts[-1])
    if layer == "L2":
        calls = judge.await_args_list
        assert [c.kwargs["text"] for c in calls] == [parts[-1], " ".join(parts), "".join(parts)]
        assert len({c.kwargs["dedup_id"] for c in calls}) == 3
        assert len({c.kwargs["deadline_at"] for c in calls}) == 1
        monkeypatch.setattr(events, "analyze_text", analysis_service.analyze_text)
    ids = [str(i) for i in range(1, len(parts) + 1)]
    assert result.incident_id == 42 and result.layer == layer
    assert result.trace["split"] == {"form": form, "message_ids": ids}
    assert result.dry_run is shadow
    assert [a.message_id for a in result.actions if a.type == "delete_message"] == (
        [] if shadow else ids
    )
    monkeypatch.setattr(ingress, "claim", AsyncMock(return_value=EventResponse(incident_id=42)))
    assert not (await send(len(parts), parts[-1])).actions
    monkeypatch.setattr(ingress, "claim", AsyncMock(return_value=None))
    assert (await send(12, "ок")).action == "allow"
    journal.assert_awaited_once()
