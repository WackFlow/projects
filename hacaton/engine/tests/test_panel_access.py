"""Owner-granted Telegram panel permissions, exercised with real session dependencies."""

from datetime import UTC, datetime

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update

from app.config import get_settings
from app.db import get_session_factory
from app.models import (
    AuditLog,
    Chat,
    ChatRank,
    ChatSettings,
    Incident,
    Membership,
    Organization,
    User,
)
from app.services.auth_service import create_session, user_primary_org
from app.services.chat_staff import set_rank

P = "/api/panel"
Headers = dict[str, str]


async def setup_panel() -> tuple[Headers, Headers, Chat, Chat, Incident, Incident]:
    async with get_session_factory().begin() as db:
        owner = User(name="Owner", telegram_id=101)
        moderator = User(name="Moderator", telegram_id=102)
        db.add_all([owner, moderator])
        await db.flush()
        org = Organization(name="Org", slug="org", owner_user_id=owner.id, status="approved")
        db.add(org)
        await db.flush()
        db.add(Membership(org_id=org.id, user_id=owner.id, role="owner"))
        first, other = [
            Chat(
                org_id=org.id,
                external_id=str(i),
                settings=ChatSettings(admins=["101"], rules_text="policy"),
            )
            for i in (-11, -12)
        ]
        db.add_all([first, other])
        await db.flush()
        incident, hidden = [
            Incident(
                org_id=org.id, chat_id=c.id, external_chat_id=c.external_id, trace=[{"step": c.id}]
            )
            for c in (first, other)
        ]
        db.add_all([incident, hidden])
        owner_headers, mod_headers = [
            {"Authorization": f"Bearer {await create_session(db, u.id)}"}
            for u in (owner, moderator)
        ]
        return owner_headers, mod_headers, first, other, incident, hidden


async def grant(client: AsyncClient, owner: Headers, chat: Chat, rank: str) -> str:
    path = f"{P}/chats/{chat.id}/staff/102"
    assert (await client.put(path, headers=owner, json={"rank": rank})).status_code == 200
    path += "/panel-access"
    assert (await client.put(path, headers=owner, json={"enabled": True})).status_code == 200
    return path


async def test_panel_integration_status_and_clear(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner, mod, chat, *_ = await setup_panel()
    settings = get_settings()
    monkeypatch.setattr(settings, "public_base_url", "https://panel.example/")
    monkeypatch.setattr(settings, "max_webhook_secret", "mock-webhook-value")
    monkeypatch.setattr(settings, "max_api_base_url", "https://api.example/?key=mock-query")
    monkeypatch.setattr(settings, "max_profile", "readonly")
    async with get_session_factory().begin() as db:
        other = Organization(name="Other", slug="other", status="approved")
        db.add(other)
        await db.flush()
        db.add_all(
            [
                Chat(org_id=chat.org_id, platform="vk", external_id="2000000041"),
                Chat(org_id=other.id, platform="vk", external_id="2000000042"),
            ]
        )
    path = f"{P}/integrations"
    values = {
        "max_bot_token": "mock-max-value",
        "vk_group_token": "mock-group-value",
        "vk_callback_secret": "mock-callback-value",
        "vk_confirmation_code": "mock-code-value",
    }
    saved = await client.put(path, headers=owner, json={**values, "vk_group_id": "41"})
    for response in (saved, await client.get(path, headers=owner)):
        assert response.status_code == 200
        assert "mock-" not in response.text
        assert response.json()["max"] == {
            "token_configured": True,
            "webhook_secret_configured": True,
            "api_base_url": "https://api.example",
            "profile": "readonly",
            "webhook_url": f"https://panel.example/api/v1/max/webhook?org_id={chat.org_id}",
        }
        assert response.json()["vk"]["linked_peer_ids"] == ["2000000041"]
    clear = {
        "clear_max_token": True,
        "clear_vk_callback_secret": True,
        "clear_vk_confirmation_code": True,
    }
    assert (await client.put(path, headers=mod, json=clear)).status_code == 403
    assert (await client.get(path, headers=owner)).json()["max"]["token_configured"]
    cleared = await client.put(path, headers=owner, json=clear)
    for response in (cleared, await client.get(path, headers=owner)):
        assert response.status_code == 200
        data = response.json()
        assert not data["max"]["token_configured"]
        assert data["vk"]["token_configured"]
        assert not data["vk"]["callback_secret_configured"]
        assert not data["vk"]["confirmation_code_configured"]


@pytest.mark.parametrize("rank,level", [("helper", 1), ("moderator", 2)])
async def test_scoped_reads_and_appeals(client: AsyncClient, rank: str, level: int) -> None:
    owner, mod, chat, other, inc, hidden = await setup_panel()
    path = f"{P}/chats/{chat.id}"
    assert (
        await client.put(f"{path}/staff/102/panel-access", headers=owner, json={"enabled": True})
    ).status_code == 404
    assert (
        await client.put(f"{path}/staff/102", headers=owner, json={"rank": rank})
    ).status_code == 200
    assert (await client.get(f"{P}/organizations", headers=mod)).json()["organizations"] == []
    assert (
        await client.post(f"{P}/organizations/select", headers=mod, json={"org_id": chat.org_id})
    ).status_code == 404
    grant_path = await grant(client, owner, chat, rank)
    selected = await client.post(
        f"{P}/organizations/select", headers=mod, json={"org_id": chat.org_id}
    )
    assert selected.json()["active_org_id"] == chat.org_id
    org = selected.json()["organizations"][0]
    assert org["panel_rank"] == level and not org["full_access"] and "plan" not in org
    me = (await client.get(f"{P}/me", headers=mod)).json()
    assert me["chats_count"] == 1 and me["role"] == "chat_moderator"
    chats = (await client.get(f"{P}/chats?limit=1", headers=mod)).json()
    assert chats["total"] == 1 and not chats["has_more"] and chats["next_cursor"] is None
    assert chats["items"][0]["id"] == chat.id and chats["items"][0]["settings"] == {}
    assert (await client.get(path, headers=mod)).json() == chats["items"][0]
    assert (await client.get(f"{P}/chats/{other.id}", headers=mod)).status_code == 404
    incidents = (await client.get(f"{P}/incidents?limit=1", headers=mod)).json()
    assert incidents["total"] == 1 and not incidents["has_more"]
    assert incidents["items"][0]["trace"] == [{"step": chat.id}]
    assert (await client.get(f"{P}/incidents?chat_id={other.id}", headers=mod)).json()["total"] == 0
    for row, code in ((inc, 200), (hidden, 404)):
        url = f"{P}/incidents/{row.id}"
        assert (await client.get(f"{url}/executions", headers=mod)).status_code == code
        assert (await client.post(f"{url}/appeal", headers=mod, json={})).status_code == code
        assert (
            await client.post(f"{url}/feedback", headers=mod, json={"label": "needs_review"})
        ).status_code == code
    for kind, body in (("appeal", {}), ("feedback", {"label": "needs_review"})):
        foreign = await client.post(f"{P}/incidents/{hidden.id}/{kind}", headers=owner, json=body)
        assert (
            await client.patch(
                f"{P}/appeals/{foreign.json()['id']}", headers=mod, json={"status": "resolved"}
            )
        ).status_code == 404
    appeals = (await client.get(f"{P}/appeals", headers=mod)).json()
    assert appeals["total"] == 2 and appeals["can_resolve"]
    for item in appeals["items"]:
        assert item["incident"]["id"] == inc.id
        assert (
            await client.patch(
                f"{P}/appeals/{item['id']}", headers=mod, json={"status": "resolved"}
            )
        ).status_code == 200
    for suffix in ("policies", "policies/export", "staff"):
        assert (await client.get(f"{path}/{suffix}", headers=mod)).status_code == 403
    assert (await client.patch(path, headers=mod, json={"mode": "off"})).status_code == 403
    assert (await client.put(grant_path, headers=mod, json={"enabled": True})).status_code == 403
    assert (await client.put(grant_path, headers=owner, json={"enabled": False})).status_code == 200
    assert (await client.get(f"{P}/appeals", headers=mod)).status_code == 403
    async with get_session_factory()() as db:
        actions = set(await db.scalars(select(AuditLog.action)))
        assert {"chat.panel.grant", "chat.panel.revoke"} <= actions
        user = await db.scalar(select(User).where(User.telegram_id == 102))
        assert user and (await user_primary_org(db, user))[0] is None


@pytest.mark.parametrize("rank,lower", [("senior", "moderator"), ("admin", "senior")])
async def test_chat_policy_and_hierarchy(client: AsyncClient, rank: str, lower: str) -> None:
    owner, mod, chat, other, inc, _ = await setup_panel()
    await grant(client, owner, chat, rank)
    await grant(client, owner, other, "helper")
    path = f"{P}/chats/{chat.id}"
    assert (
        await client.patch(f"{P}/chats/{other.id}", headers=mod, json={"mode": "off"})
    ).status_code == 403
    assert (
        await client.patch(path, headers=mod, json={"settings": {"rules_text": "new"}})
    ).status_code == 200
    for payload in (
        {"settings": {"admins": ["102"]}},
        {"network_id": 1},
        {"log_chat_id": "1"},
        {"clear_lols_api_key": True},
        {"settings": {"lols_api_key": "x"}},
    ):
        assert (await client.patch(path, headers=mod, json=payload)).status_code == 403
    policies = f"{path}/policies"
    exported = (await client.get(f"{policies}/export", headers=mod)).json()
    assert exported["config"]["rules_text"] == "new" and "admins" not in exported["config"]
    exported["config"]["rules_text"] = "imported"
    assert (await client.post(f"{policies}/import", headers=mod, json=exported)).status_code == 200
    exported["config"]["admins"] = ["102"]
    assert (await client.post(f"{policies}/import", headers=mod, json=exported)).status_code == 403
    versions = (await client.get(policies, headers=mod)).json()["items"]
    assert all("admins" not in item["config"] for item in versions)
    assert (
        await client.patch(path, headers=owner, json={"settings": {"admins": ["103"]}})
    ).status_code == 200
    result = await client.post(
        f"{policies}/rollback", headers=mod, json={"version_id": versions[-1]["id"]}
    )
    assert result.status_code == 200 and "admins" not in result.json()["config"]
    assert (await client.get(path, headers=owner)).json()["settings"]["admins"] == ["103"]
    staff = f"{path}/staff"
    assert (await client.put(f"{staff}/103", headers=mod, json={"rank": lower})).status_code == 200
    assert (await client.delete(f"{staff}/103", headers=mod)).status_code == 200
    assert (await client.put(f"{staff}/104", headers=owner, json={"rank": rank})).status_code == 200
    for user in (102, 104):
        assert (await client.delete(f"{staff}/{user}", headers=mod)).status_code == 403
        assert (
            await client.put(f"{staff}/{user}", headers=mod, json={"rank": lower})
        ).status_code == 403
    for higher in (rank, "director"):
        assert (
            await client.put(f"{staff}/103", headers=mod, json={"rank": higher})
        ).status_code == 403
    for url in (
        "llm",
        "llm/spend",
        "usage",
        "organization/members",
        "api-keys",
        "stats",
        "audit",
        "invitations",
        "integrations",
        "analytics/dashboard",
        "privacy/export",
        "tickets",
        "requests",
        "audience",
        "webhooks",
        "onboarding",
        "superadmin/metrics",
    ):
        assert (await client.get(f"{P}/{url}", headers=mod)).status_code == 403, url
    for method, url, body in (
        ("PUT", "billing/plan", {"org_id": chat.org_id, "plan": "trial"}),
        ("PATCH", "organization", {"name": "New"}),
        ("DELETE", "organization", {"confirmation": "Org"}),
        ("POST", "api-keys", {"name": "blocked"}),
        ("PUT", "llm", {"reset": True}),
        ("POST", f"chats/{chat.id}/unlink", {}),
        ("POST", f"chats/{chat.id}/link-code", {}),
        ("PATCH", f"incidents/{inc.id}", {"status": "approved"}),
        ("DELETE", f"incidents/{inc.id}", {}),
    ):
        assert (
            await client.request(method, f"{P}/{url}", headers=mod, json=body)
        ).status_code == 403, url


async def test_director_and_live_revocation(client: AsyncClient) -> None:
    owner, mod, chat, other, _, _ = await setup_panel()
    grant_url = await grant(client, owner, chat, "director")
    assert (
        await client.put(
            grant_url, headers=owner, json={"enabled": True, "expected_rank": "helper"}
        )
    ).status_code == 409
    assert (await client.get(f"{P}/me", headers=mod)).json()["full_access"]
    assert (await client.get(f"{P}/chats", headers=mod)).json()["total"] == 2
    assert (
        await client.patch(f"{P}/organization", headers=mod, json={"name": "New"})
    ).status_code == 200
    assert (
        await client.put(f"{P}/chats/{other.id}/staff/103", headers=mod, json={"rank": "admin"})
    ).status_code == 200
    assert (
        await client.post(f"{P}/api-keys", headers=mod, json={"name": "allowed"})
    ).status_code == 200
    assert (await client.get(f"{P}/llm", headers=mod)).status_code == 200
    assert (await client.put(grant_url, headers=mod, json={"enabled": True})).status_code == 403
    assert (
        await client.post(f"{P}/invitations", headers=mod, json={"role": "owner"})
    ).status_code == 403
    async with get_session_factory().begin() as db:
        await db.execute(update(ChatRank).where(ChatRank.chat_id == chat.id).values(rank="helper"))
    assert (await client.get(f"{P}/api-keys", headers=mod)).status_code == 403
    await grant(client, owner, chat, "helper")
    async with get_session_factory().begin() as db:
        await set_rank(db, chat, "102", "moderator", actor_id="101", creator=True)
    assert (await client.get(f"{P}/chats", headers=mod)).status_code == 403
    await grant(client, owner, chat, "director")
    assert (await client.delete(f"{P}/chats/{chat.id}/staff/102", headers=owner)).status_code == 200
    assert (await client.get(f"{P}/api-keys", headers=mod)).status_code == 403


async def test_status_telegram_binding_and_tenant_switch(client: AsyncClient) -> None:
    owner, mod, chat, _, _, _ = await setup_panel()
    await grant(client, owner, chat, "senior")
    async with get_session_factory().begin() as db:
        user = await db.scalar(select(User).where(User.telegram_id == 102))
        assert user is not None
        foreign = Organization(name="Other", slug="other", status="approved", owner_user_id=user.id)
        db.add(foreign)
        await db.flush()
        db.add(Membership(org_id=foreign.id, user_id=user.id, role="owner"))
        user.active_org_id = foreign.id
    assert (await client.get(f"{P}/me", headers=mod)).json()["full_access"]
    assert (
        await client.post(f"{P}/organizations/select", headers=mod, json={"org_id": chat.org_id})
    ).status_code == 200
    assert (await client.get(f"{P}/api-keys", headers=mod)).status_code == 403
    for change, restore in (
        (update(Chat).values(status="disabled"), update(Chat).values(status="active")),
        (update(Chat).values(platform="vk"), update(Chat).values(platform="telegram")),
        (
            update(User).where(User.id == user.id).values(telegram_id=103),
            update(User).where(User.id == user.id).values(telegram_id=102),
        ),
        (
            update(Organization).values(status="pending"),
            update(Organization).values(status="approved"),
        ),
        (update(Organization).values(is_demo=True), update(Organization).values(is_demo=False)),
        (
            update(Organization).values(deleted_at=datetime.now(UTC)),
            update(Organization).values(deleted_at=None),
        ),
    ):
        async with get_session_factory().begin() as db:
            await db.execute(change)
        assert (await client.get(f"{P}/chats", headers=mod)).status_code == 403
        assert (
            await client.post(
                f"{P}/organizations/select", headers=mod, json={"org_id": chat.org_id}
            )
        ).status_code == 404
        async with get_session_factory().begin() as db:
            await db.execute(restore)
        assert (await client.get(f"{P}/chats", headers=mod)).status_code == 200
