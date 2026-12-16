"""Cross-feature contracts for moderation, volatile context and adapter polling."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.cache.base import MemoryCache, get_cache, get_context_cache
from app.db import get_session_factory
from app.models.entities import ActionExecution, ActionRateBucket, Chat, Incident
from app.services import action_outbox
from app.services.audience_service import enqueue_action
from app.services.event_service import _check_raid_duplicate
from app.services.simhash import assign_simhash_cluster
from tests.conftest import INTERNAL_HEADERS
from tests.test_action_outbox import _make_org_chat
from tests.test_cache_stage3 import _make_caches
from tests.test_stage6_engine import _event, _join_event, _patch_chat, _setup_chat


def _message(chat: str, user: str, mid: str, text: str) -> dict[str, Any]:
    return {
        "platform": "telegram",
        "type": "message",
        "chat": {"external_id": chat},
        "user": {"id": user},
        "message": {"id": mid, "text": text},
    }


@pytest.mark.parametrize("signal", ["flood", "raid_duplicate", "antiraid"])
async def test_shadow_antiraid_records_decision_without_execution(
    client: AsyncClient, signal: str
) -> None:
    ext = "-98101"
    token, _, chat_id = await _setup_chat(client, ext)
    await _patch_chat(
        client,
        token,
        chat_id,
        shadow_mode=True,
        settings={
            "antiraid": {
                "enabled": True,
                "messages_per_10s": 1,
                "duplicate_threshold": 2,
                "joins_per_minute": 2,
            }
        },
    )
    if signal == "antiraid":
        first, second = [
            _join_event(ext, uid, username=f"user{uid}", name="Guest", is_premium=True)
            for uid in ("41", "42")
        ]
    else:
        text = "Встречаемся сегодня после обеда"
        first = _message(ext, "41", "1", text)
        second = _message(ext, "41" if signal == "flood" else "42", "2", text)
    await _event(client, first)
    decision = await _event(client, second)
    assert decision["trace"]["L0"][signal] is True
    assert decision["dry_run"] is True
    assert decision["actions"] == []
    async with get_session_factory()() as session:
        incident = await session.get(Incident, decision["incident_id"])
        assert incident is not None and incident.dry_run
        execution_id = await session.scalar(
            select(ActionExecution.id).where(ActionExecution.chat_id == chat_id)
        )
        assert execution_id is None


async def test_shadow_replay_keeps_masked_context_once(client: AsyncClient) -> None:
    ext = "-98102"
    org_id, chat_id, _ = await _make_org_chat("shadow-replay", ext)
    async with get_session_factory()() as session:
        chat = await session.get(Chat, chat_id)
        assert chat is not None
        chat.shadow_mode = True
        await session.commit()
    payload = _message(ext, "77", "42", "Почта user@example.com и телефон +7 999 123-45-67")
    payload["update_id"] = 42
    first = await _event(client, payload)
    replay = await _event(client, payload)
    assert replay["trace"]["L0"]["duplicate"] is True
    volatile = get_context_cache().scope(org_id=org_id, chat_id=chat_id)
    shared = get_cache().scope(org_id=org_id, chat_id=chat_id)
    for key in ("chatbuf", "msgs:77"):
        (entry,) = await volatile.get_list(key)
        assert entry["id"] == "42"
        assert "[EMAIL]" in entry["text"] and "[PHONE]" in entry["text"]
        assert "user@example.com" not in entry["text"] and "999" not in entry["text"]
        assert await shared.get_list(key) == []
    assert first["actions"] == replay["actions"] == []
    assert first["dry_run"] is replay["dry_run"] is True


async def test_duplicate_threshold_counts_distinct_authors_on_both_caches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock, memory, redis, _ = _make_caches(monkeypatch)
    settings = {"enabled": True, "duplicate_threshold": 3}
    text = "Встречаемся сегодня после обеда"
    for cache in (memory, redis):
        scoped = cache.scope(org_id=1, chat_id=2)
        hits = [
            await _check_raid_duplicate(scoped, user, text, settings)
            for user in ("1", "1", "2", "3")
        ]
        assert hits == [False, False, False, True], type(cache).__name__
        clock.advance(181)
        assert not await _check_raid_duplicate(scoped, "4", text, settings)


async def test_simhash_counts_each_match_within_organization() -> None:
    cache = MemoryCache()
    text = "Встречаемся сегодня после обеда"
    sizes: list[int] = []
    for org in (1, 2, 1, 1):
        result = await assign_simhash_cluster(cache, text=text, org_id=org)
        assert result is not None
        sizes.append(result.cluster_size)
    assert sizes == [1, 1, 2, 3]


async def test_campaign_variants_do_not_merge_unrelated_conversations() -> None:
    cache = MemoryCache()
    template = (
        "Weekly community bulletin please visit the main hall to register for our upcoming "
        "workshop today"
    )
    variants = [
        template + " @alpha 1200 \u2605",
        template + " @beta 3400 \u2606",
        template.replace("today", "tomorrow") + " @beta 3400 \u2606",
    ]
    clusters = set()
    for size, message in enumerate(variants, start=1):
        result = await assign_simhash_cluster(cache, text=message, org_id=42, network_id=size)
        assert result is not None and result.cluster_size == size
        clusters.add(result.cluster_id)
    assert len(clusters) == 1
    for message in ("What time is the train?", "The build passed on the second attempt"):
        other = await assign_simhash_cluster(cache, text=message, org_id=42)
        assert other is not None and not other.matched and other.cluster_size == 1


async def test_platform_polls_share_persisted_global_budget(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    org_id, telegram_id, _ = await _make_org_chat("poll-budget", "-98103")
    now = datetime.now(UTC) + timedelta(minutes=1)
    async with get_session_factory()() as session:
        telegram = await session.get(Chat, telegram_id)
        assert telegram is not None
        vk = Chat(org_id=org_id, platform="vk", external_id="2000000001")
        session.add(vk)
        await session.flush()
        for chat in (vk, telegram):
            await enqueue_action(
                session,
                org_id=org_id,
                chat=chat,
                action_type="reply",
                action_payload={"type": "reply", "text": "Спасибо"},
                chat_external_id=chat.external_id,
                verdict={"source": "test"},
            )
        session.add(ActionRateBucket(key=action_outbox.GLOBAL_BUCKET_KEY, tokens=1, updated_at=now))
        await session.commit()

    class Clock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return now.astimezone(tz)

    monkeypatch.setattr(action_outbox, "datetime", Clock)

    async def poll(**params: str) -> list[dict[str, Any]]:
        response = await client.get(
            "/internal/action-queue", headers=INTERNAL_HEADERS, params=params
        )
        assert response.status_code == 200, response.text
        return response.json()["items"]

    (tg_item,) = await poll()
    assert tg_item["platform"] == "telegram" and tg_item["chat_id"] == "-98103"
    assert await poll(platform="vk") == []
    now += timedelta(seconds=1)
    (vk_item,) = await poll(platform="vk")
    assert vk_item["platform"] == "vk" and vk_item["chat_id"] == "2000000001"
    assert vk_item["attempts"] == vk_item["claim_generation"] == 1
    assert vk_item["idempotency_key"] != tg_item["idempotency_key"]
    assert await poll(platform="vk") == []
