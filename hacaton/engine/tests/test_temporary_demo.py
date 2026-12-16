"""Exercise the temporary demo through the same login and reads as the console."""

from collections import Counter
from datetime import timedelta

from httpx import AsyncClient
from sqlalchemy import select

from app.db import get_session_factory
from app.models.entities import (
    ActionExecution,
    AudienceEvent,
    AuditLog,
    Chat,
    ChatDailyStat,
    ChatRank,
    ChatSettings,
    Incident,
    IncidentAppeal,
    Organization,
    PolicyVersion,
    Webhook,
    WebhookDelivery,
)
from app.pipeline.base import Category
from app.services.maintenance_service import purge_expired_demo_organizations


async def _login(client: AsyncClient) -> tuple[int, dict[str, str]]:
    response = await client.post("/api/panel/auth/demo")
    assert response.status_code == 200, response.text
    data = response.json()
    return data["org"]["id"], {"Authorization": f"Bearer {data['token']}"}


async def test_demo_console_history(client: AsyncClient) -> None:
    org_id, auth = await _login(client)
    response = await client.get("/api/panel/incidents?limit=200", headers=auth)
    items = response.json()["items"]
    assert len(items) == response.json()["total"]
    assert {row["category"] for row in items} == {category.value for category in Category}
    assert {row["action_taken"] for row in items} >= {
        "warn",
        "delete",
        "ban",
        "mute",
        "kick",
        "queued_review",
    }
    assert any(row["dry_run"] for row in items)
    for row in items:
        trace = row["trace"]
        assert trace["L0"]["normal"] and trace["L1"]["findings"] == row["findings"]
        assert trace["L2"]["called"] is False
        assert trace["decision"]["score"] == row["score"]
        assert trace["decision"]["suppressed"] == row["dry_run"]
        if row["dry_run"]:
            assert trace["decision"]["suppressed_actions"]
            assert not row["actions"] and not row["action_taken"]
    appeals = (await client.get("/api/panel/appeals", headers=auth)).json()["items"]
    assert Counter(row["status"] for row in appeals) == {"open": 2, "resolved": 1, "rejected": 1}
    incidents = {row["id"]: row for row in items}
    for appeal in appeals:
        row = incidents[appeal["incident_id"]]
        assert not row["dry_run"] and appeal["reason"] and appeal["sla_due_at"]
        assert bool(appeal["resolved_at"]) == (appeal["status"] != "open")
        if appeal["status"] == "resolved":
            assert appeal["label"] == "false_positive" and row["status"] == "approved"
        else:
            assert row["status"] == ("appealed" if appeal["status"] == "open" else "rejected")
    async with get_session_factory()() as session:
        chats = (await session.scalars(select(Chat).where(Chat.org_id == org_id))).all()
        assert 4 <= len(chats) <= 6
        assert {chat.platform for chat in chats} == {"telegram", "vk", "max"}
        for chat in chats:
            ranks = await session.scalars(select(ChatRank.rank).where(ChatRank.chat_id == chat.id))
            assert set(ranks) == {"helper", "moderator", "senior"}
            stats = (
                await session.scalars(select(ChatDailyStat).where(ChatDailyStat.chat_id == chat.id))
            ).all()
            assert len({stat.day for stat in stats}) == 14
            assert len({stat.messages_total for stat in stats}) > 7
            rows = [row for row in items if row["chat_id"] == chat.external_id]
            assert rows and all(row["dry_run"] == chat.shadow_mode for row in rows)
            assert sum(stat.incidents_total for stat in stats) == len(rows)
            for stat in stats:
                assert stat.org_id == org_id and stat.messages_total > stat.incidents_total
                assert stat.incidents_total == sum(stat.categories.values())
                assert stat.categories == Counter(
                    row["category"] for row in rows if row["created_at"][:10] == stat.day
                )


async def test_demo_terminal_samples_and_cleanup(client: AsyncClient) -> None:
    old, auth = await _login(client)
    fresh, other = await _login(client)
    dead = (await client.get("/api/panel/outbox/dead", headers=auth)).json()["items"]
    assert len(dead) == 2 and all(row["org_id"] == old and row["dead_at"] for row in dead)
    path = f"/api/panel/outbox/{dead[0]['id']}/requeue"
    assert (await client.post(path, headers=other)).status_code == 404
    assert (await client.post(path, headers=auth)).status_code == 409
    deliveries = (await client.get("/api/panel/webhooks/deliveries", headers=auth)).json()["items"]
    assert len(deliveries) > 2
    assert all(row["status"] == "delivered" and row["http_status"] == 204 for row in deliveries)
    assert (
        await client.post(
            f"/api/panel/webhooks/deliveries/{deliveries[0]['id']}/requeue", headers=auth
        )
    ).status_code == 403
    async with get_session_factory()() as session:
        assert all(
            not hook.enabled and not hook.secret_enc and ".invalid/" in hook.url
            for hook in await session.scalars(select(Webhook))
        )
        assert set(await session.scalars(select(ActionExecution.status))) == {"dead"}
        assert set(await session.scalars(select(WebhookDelivery.status))) == {"delivered"}
        old_ids = set(await session.scalars(select(Chat.id).where(Chat.org_id == old)))
        org = await session.get(Organization, old)
        assert org is not None
        org.created_at -= timedelta(days=2)
        await session.flush()
        assert await purge_expired_demo_organizations(session) == 1
        await session.commit()
    async with get_session_factory()() as session:
        for model in (
            Chat,
            ChatDailyStat,
            Incident,
            IncidentAppeal,
            PolicyVersion,
            AudienceEvent,
            AuditLog,
            Webhook,
            WebhookDelivery,
            ActionExecution,
        ):
            assert set(await session.scalars(select(model.org_id))) == {fresh}
        for model in (ChatSettings, ChatRank):
            assert old_ids.isdisjoint(await session.scalars(select(model.chat_id)))
    assert (await client.get("/api/panel/incidents", headers=auth)).status_code == 401
    assert (await client.get("/api/panel/incidents", headers=other)).status_code == 200
