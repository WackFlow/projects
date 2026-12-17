"""Advanced settings, policy history and organization copy boundaries."""

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.db import get_session_factory
from app.models import AuditLog, Chat, ChatSettings, Organization, PolicyVersion
from app.services.policy_service import validate_advanced
from tests.test_panel_access import P, grant, setup_panel


@pytest.mark.parametrize(
    "invalid",
    [
        None,
        [],
        {"vision_enabled": 1},
        {"captcha_enabled": "false"},
        {"trust_threshold": True},
        {"trust_threshold": 101},
        {"sticker_ttl_days": 0},
        {"delete_types": ["other"]},
        {"delete_types": ["voice", "voice"]},
        {"warn_threshold": -1},
        {"warn_action": "delete"},
        {"warn_minutes": 0},
        {"night_start": 24},
        {"night_enabled": True, "night_start": 7},
        {"utc_offset": -13},
        {"sandbox_minutes": 10081},
        {"admins": ["102"]},
    ],
)
def test_invalid_advanced(invalid: object) -> None:
    with pytest.raises(ValueError):
        validate_advanced(invalid)


async def test_advanced_history(client: AsyncClient) -> None:
    owner, mod, chat, other, *_ = await setup_panel()
    path = f"{P}/chats/{chat.id}"
    initial = (await client.get(path, headers=owner)).json()["settings"]["advanced"]
    assert initial["trust_threshold"] == 50 and initial["sticker_ttl_days"] == 7
    assert not initial["vision_enabled"] and initial["warn_threshold"] == 0
    await grant(client, owner, chat, "senior")
    body = {"settings": {"advanced": {"warn_threshold": 3, "delete_types": ["join", "photo"]}}}
    foreign = await client.patch(f"{P}/chats/{other.id}", headers=mod, json=body)
    assert foreign.status_code == 403
    first = (await client.patch(path, headers=mod, json=body)).json()
    assert first["policy_version"] == chat.policy_version + 1
    config = first["settings"]["advanced"]
    assert config == {**initial, **body["settings"]["advanced"]}
    second = await client.patch(
        path, headers=mod, json={"settings": {"advanced": {"stt_enabled": True}}}
    )
    assert second.json()["settings"]["advanced"] == {**config, "stt_enabled": True}
    invalid = {"advanced": {"warn_action": "delete"}}
    assert (await client.patch(path, headers=mod, json={"settings": invalid})).status_code == 400
    doc = {"schema_version": "1.0", "config": invalid}
    response = await client.post(f"{path}/policies/import", headers=mod, json=doc)
    assert response.status_code == 400
    response = await client.post(
        f"{path}/policies/rollback", headers=mod, json={"version": first["policy_version"]}
    )
    assert response.status_code == 200
    exported = (await client.get(f"{path}/policies/export", headers=mod)).json()
    assert exported["config"]["advanced"] == config
    assert exported["policy_version"] == first["policy_version"] + 2


@pytest.mark.parametrize("rank", ["helper", "moderator", "senior", "admin", "director"])
async def test_copy_requires_owner(client: AsyncClient, rank: str) -> None:
    owner, mod, chat, *_ = await setup_panel()
    await grant(client, owner, chat, rank)
    path = f"{P}/chats/{chat.id}"
    assert (await client.post(f"{path}/copy-to-org", headers=mod)).status_code == 403
    if rank in {"helper", "moderator"}:
        body = {"settings": {"advanced": {"vision_enabled": True}}}
        assert (await client.patch(path, headers=mod, json=body)).status_code == 403
        assert (await client.get(path, headers=mod)).json()["settings"] == {}


async def test_copy_only_active_tenant_policy(client: AsyncClient) -> None:
    owner, _, source, target, *_ = await setup_panel()
    async with get_session_factory().begin() as db:
        org = Organization(name="Elsewhere", slug="elsewhere", status="approved")
        db.add(org)
        await db.flush()
        foreign = Chat(org_id=org.id, external_id="-20", settings=ChatSettings())
        paused = Chat(
            org_id=source.org_id, external_id="-21", status="paused", settings=ChatSettings()
        )
        db.add_all([foreign, paused])
        dest = await db.get(Chat, target.id)
        st = await db.get(ChatSettings, target.id)
        assert dest and st
        dest.shadow_mode = True
        st.admins, st.whitelist, st.lockdown = ["222"], ["333"], True
        st.lols_api_key_enc = "sentinel"
    path = f"{P}/chats/{source.id}"
    body = {"mode": "auto", "settings": {"stop_words": ["abc"], "advanced": {"trust_threshold": 0}}}
    first = (await client.patch(path, headers=owner, json=body)).json()
    for denied in (foreign, paused):
        response = await client.post(f"{P}/chats/{denied.id}/copy-to-org", headers=owner)
        assert response.status_code == 404
    result = await client.post(f"{path}/copy-to-org", headers=owner)
    assert result.json() == {"copied": 1}
    async with get_session_factory()() as db:
        dest = await db.get(Chat, target.id)
        st = await db.get(ChatSettings, target.id)
        assert dest and st and dest.mode == "auto" and dest.shadow_mode
        assert st.admins == ["222"] and st.whitelist == ["333"] and st.lockdown
        assert st.lols_api_key_enc == "sentinel" and st.stop_words == ["abc"]
        assert st.advanced == first["settings"]["advanced"]
        assert dest.policy_version == target.policy_version + 1
        version = await db.scalar(select(PolicyVersion).where(PolicyVersion.chat_id == dest.id))
        assert version and version.config["advanced"] == st.advanced and version.created_by_user_id
        assert await db.scalar(select(AuditLog).where(AuditLog.action == "chat.policy.copy_to_org"))
        for untouched in (foreign, paused):
            row = await db.get(Chat, untouched.id)
            assert row and row.policy_version == untouched.policy_version
    assert (await client.get(path, headers=owner)).json() == first
