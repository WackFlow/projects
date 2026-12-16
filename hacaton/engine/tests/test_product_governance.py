"""Phase 5: RBAC, recovery, tiers, shadow dry-run, policy rollback/import/export, digests."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select

from app.config import get_settings
from app.db import get_session_factory
from app.models.entities import (
    ActionExecution,
    Incident,
    Organization,
    Strike,
    User,
)
from app.services.auth_service import create_session
from app.services.digest_service import run_digest_cycle
from tests.conftest import INTERNAL_HEADERS, approve_test_org, provision_groups

PASSWORD = "hard-pass-98765"


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _event(chat_ext: str, mid: str, text: str) -> dict[str, object]:
    return {
        "type": "message",
        "platform": "telegram",
        "chat": {"external_id": chat_ext, "title": "Phase5 chat"},
        "user": {"id": "501", "username": "p5user"},
        "message": {"id": mid, "text": text},
    }


async def _register(
    client: AsyncClient,
    email: str,
    org_name: str,
    *,
    password: str = PASSWORD,
    invite_code: str | None = None,
    approve: bool = True,
) -> tuple[str, dict]:
    payload = {
        "email": email,
        "password": password,
        "name": org_name,
        "org_name": org_name,
    }
    if invite_code:
        payload["invite_code"] = invite_code
    response = await client.post("/api/panel/auth/register", json=payload)
    assert response.status_code == 200, response.text
    data = response.json()
    if approve:
        await approve_test_org(int(data["org"]["id"]))
    return str(data["token"]), data


async def _api_key(client: AsyncClient, token: str) -> str:
    response = await client.post("/api/panel/api-keys", headers=_auth(token), json={"name": "p5"})
    assert response.status_code == 200, response.text
    return str(response.json()["api_key"])


async def _create_chat(client: AsyncClient, org_id: int, external_id: str) -> int:
    await provision_groups(org_id, external_id)
    response = await client.post(
        "/internal/chats/ensure",
        headers=INTERNAL_HEADERS,
        json={
            "org_id": org_id,
            "platform": "telegram",
            "external_chat_id": external_id,
            "title": "P5 chat",
        },
    )
    assert response.status_code == 200, response.text
    return int(response.json()["chat_id"])


async def test_manual_approval_verified_domain_invite_auto_approval_and_onboarding(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _token, pending = await _register(client, "pending@example.com", "Pending Org", approve=False)
    assert pending["org"]["status"] == "pending"

    monkeypatch.setattr(get_settings(), "verified_email_domains", "corp.example")
    token_domain, domain_org = await _register(
        client, "owner@corp.example", "Verified Domain Org", approve=False
    )
    assert domain_org["org"]["status"] == "approved"

    # Superadmin platform invite auto-approves organization onboarding.
    settings = get_settings()
    monkeypatch.setattr(settings, "superadmin_telegram_ids", "900001")
    async with get_session_factory()() as session:
        admin = User(
            email="sa@example.com",
            password_hash=None,
            name="Superadmin",
            telegram_id=900001,
        )
        session.add(admin)
        await session.flush()
        sa_token = await create_session(session, admin.id)
        await session.commit()
    invite = await client.post(
        "/api/panel/superadmin/invites",
        headers=_auth(sa_token),
        json={"note": "partner", "ttl_days": 3},
    )
    assert invite.status_code == 200, invite.text
    invite_code = invite.json()["token"]
    listed = await client.get("/api/panel/superadmin/invites", headers=_auth(sa_token))
    assert listed.status_code == 200
    assert any(item["id"] == invite.json()["id"] for item in listed.json()["items"])
    token_invited, invited = await _register(
        client, "invited@example.com", "Invited Org", invite_code=invite_code, approve=False
    )
    assert invited["org"]["status"] == "approved"
    bad_code = await client.post(
        "/api/panel/auth/register",
        json={
            "email": "badinvite@example.com",
            "password": PASSWORD,
            "name": "Bad",
            "org_name": "Bad",
            "invite_code": "inv_not_valid",
        },
    )
    assert bad_code.status_code == 400

    # Member invitation: register with invite code joins org with role.
    owner_chat = await _create_chat(client, int(invited["org"]["id"]), "-5001")
    assert owner_chat
    member_invite = await client.post(
        "/api/panel/invitations",
        headers=_auth(token_invited),
        json={"email": "member@example.com", "role": "admin"},
    )
    assert member_invite.status_code == 200, member_invite.text
    token_member, member_data = await _register(
        client,
        "member@example.com",
        "Member Own",
        invite_code=member_invite.json()["token"],
        approve=False,
    )
    assert int(member_data["org"]["id"]) == int(invited["org"]["id"])
    orgs = await client.get("/api/panel/organizations", headers=_auth(token_member))
    assert orgs.json()["organizations"][0]["role"] == "admin"

    # Onboarding progress reflects connected chat and events.
    key = await _api_key(client, token_invited)
    first = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": key},
        json=_event("-5001", "o1", "Доброе утро, друзья!"),
    )
    assert first.status_code == 200, first.text
    onboarding = await client.get("/api/panel/onboarding/progress", headers=_auth(token_invited))
    assert onboarding.status_code == 200, onboarding.text
    data = onboarding.json()
    steps = {step["key"]: step["done"] for step in data["steps"]}
    assert data["total"] == 7
    assert steps["approved"] is True
    assert steps["chat"] is True
    assert steps["test_event"] is True
    assert 0 <= data["percent"] <= 100
    assert data["next_step"] is not None
    # Email verification step completes via recovery endpoint.
    verify_req = await client.post(
        "/api/panel/auth/email/verify/request", headers=_auth(token_domain)
    )
    assert verify_req.status_code == 200, verify_req.text
    verified = await client.post(
        "/api/panel/auth/email/verify",
        json={"token": verify_req.json()["token"]},
    )
    assert verified.status_code == 200 and verified.json()["verified"] is True
    onboarding_domain = await client.get("/api/panel/onboarding", headers=_auth(token_domain))
    assert onboarding_domain.status_code == 200
    step_map = {step["key"]: step["done"] for step in onboarding_domain.json()["steps"]}
    assert step_map["email_verified"] is True


async def test_rbac_owner_admin_viewer_matrix_transfer_and_org_delete(
    client: AsyncClient,
) -> None:
    owner_token, owner_data = await _register(client, "owner-rbac@example.com", "RBAC Org")
    org_id = int(owner_data["org"]["id"])
    admin_invite = await client.post(
        "/api/panel/invitations",
        headers=_auth(owner_token),
        json={"email": "admin-rbac@example.com", "role": "admin"},
    )
    assert admin_invite.status_code == 200
    admin_token, admin_data = await _register(
        client,
        "admin-rbac@example.com",
        "Admin Own",
        invite_code=admin_invite.json()["token"],
        approve=False,
    )
    viewer_invite = await client.post(
        "/api/panel/invitations",
        headers=_auth(owner_token),
        json={"email": "viewer-rbac@example.com", "role": "viewer"},
    )
    viewer_token, _viewer_data = await _register(
        client,
        "viewer-rbac@example.com",
        "Viewer Own",
        invite_code=viewer_invite.json()["token"],
        approve=False,
    )
    chat_id = await _create_chat(client, org_id, "-5100")

    # Viewer: read-only.
    assert (
        await client.patch(
            f"/api/panel/chats/{chat_id}", headers=_auth(viewer_token), json={"title": "x"}
        )
    ).status_code == 403
    assert (
        await client.post(
            "/api/panel/invitations",
            headers=_auth(viewer_token),
            json={"role": "viewer"},
        )
    ).status_code == 403
    assert (await client.get("/api/panel/chats", headers=_auth(viewer_token))).status_code == 200

    # Admin: can manage chats/invites/org profile, but not owner-only actions.
    assert (
        await client.patch(
            f"/api/panel/chats/{chat_id}", headers=_auth(admin_token), json={"title": "Admin title"}
        )
    ).status_code == 200
    assert (
        await client.patch(
            "/api/panel/organization",
            headers=_auth(admin_token),
            json={"name": "RBAC Org 2"},
        )
    ).status_code == 200
    assert (
        await client.post(
            "/api/panel/invitations", headers=_auth(admin_token), json={"role": "viewer"}
        )
    ).status_code == 200
    assert (
        await client.request(
            "DELETE",
            "/api/panel/organization",
            headers=_auth(admin_token),
            json={"confirmation": "RBAC Org 2"},
        )
    ).status_code == 403
    assert (
        await client.post(
            "/api/panel/organization/transfer-owner",
            headers=_auth(admin_token),
            json={"user_id": owner_data["user"]["id"]},
        )
    ).status_code == 403
    assert (
        await client.put(
            "/api/panel/billing/plan", headers=_auth(admin_token), json={"plan": "free"}
        )
    ).status_code == 403
    members = await client.get("/api/panel/organization/members", headers=_auth(viewer_token))
    assert members.status_code == 200
    assert len(members.json()["items"]) == 3

    # Owner transfers ownership to admin; old owner loses owner-only rights.
    transfer = await client.post(
        "/api/panel/organization/transfer-owner",
        headers=_auth(owner_token),
        json={"user_id": int(admin_data["user"]["id"])},
    )
    assert transfer.status_code == 200, transfer.text
    assert (
        await client.post(
            "/api/panel/organization/transfer-owner",
            headers=_auth(owner_token),
            json={"user_id": int(admin_data["user"]["id"])},
        )
    ).status_code == 403
    wrong_delete = await client.request(
        "DELETE",
        "/api/panel/organization",
        headers=_auth(admin_token),
        json={"confirmation": "wrong"},
    )
    assert wrong_delete.status_code == 400
    deleted = await client.request(
        "DELETE",
        "/api/panel/organization",
        headers=_auth(admin_token),
        json={"confirmation": "RBAC Org 2"},
    )
    assert deleted.status_code == 200, deleted.text
    orgs = await client.get("/api/panel/organizations", headers=_auth(owner_token))
    assert all(int(item["id"]) != org_id for item in orgs.json()["organizations"])


async def test_password_reset_change_and_session_revocation(
    client: AsyncClient,
) -> None:
    token, data = await _register(client, "recovery@example.com", "Recovery Org")
    login_two = await client.post(
        "/api/panel/auth/login",
        json={"email": "recovery@example.com", "password": PASSWORD},
    )
    assert login_two.status_code == 200
    second_token = login_two.json()["token"]
    # Change password rejects wrong current password, then revokes other sessions.
    wrong = await client.post(
        "/api/panel/auth/password/change",
        headers=_auth(token),
        json={"current_password": "wrong-pass-12345", "new_password": "new-pass-98765"},
    )
    assert wrong.status_code == 400
    changed = await client.post(
        "/api/panel/auth/password/change",
        headers=_auth(token),
        json={"current_password": PASSWORD, "new_password": "new-pass-98765"},
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["revoked_sessions"] >= 1
    assert (await client.get("/api/panel/me", headers=_auth(second_token))).status_code == 401
    assert (await client.get("/api/panel/me", headers=_auth(token))).status_code == 200

    reset_req = await client.post(
        "/api/panel/auth/password/reset/request", json={"email": "recovery@example.com"}
    )
    assert reset_req.status_code == 200
    reset_link = reset_req.json()["reset_link"]
    assert reset_link
    match = re.search(r"token=([^&]+)", reset_link)
    assert match is not None
    reset_token = match.group(1)
    bad_reset = await client.post(
        "/api/panel/auth/password/reset",
        json={"token": reset_token, "new_password": "password123"},
    )
    assert bad_reset.status_code == 400
    # Token was consumed before validation; issue a fresh reset token and confirm.
    reset_req2 = await client.post(
        "/api/panel/auth/password/reset/request", json={"email": "recovery@example.com"}
    )
    match2 = re.search(r"token=([^&]+)", reset_req2.json()["reset_link"])
    assert match2 is not None
    token2 = match2.group(1)
    reset_ok = await client.post(
        "/api/panel/auth/password/reset",
        json={"token": token2, "new_password": "brand-new-pass-24680"},
    )
    assert reset_ok.status_code == 200, reset_ok.text
    assert (await client.get("/api/panel/me", headers=_auth(token))).status_code == 401
    old_login = await client.post(
        "/api/panel/auth/login",
        json={"email": "recovery@example.com", "password": "new-pass-98765"},
    )
    assert old_login.status_code == 401
    new_login = await client.post(
        "/api/panel/auth/login",
        json={"email": "recovery@example.com", "password": "brand-new-pass-24680"},
    )
    assert new_login.status_code == 200, new_login.text
    invalid_reset = await client.post(
        "/api/panel/auth/password/reset",
        json={"token": "invalid-token", "new_password": "another-pass-97531"},
    )
    assert invalid_reset.status_code == 401
    _ = data


async def test_bot_privacy_diagnostics_api(client: AsyncClient) -> None:
    token, data = await _register(client, "diag@example.com", "Diag Org")
    org_id = int(data["org"]["id"])
    chat_id = await _create_chat(client, org_id, "-5200")
    report = await client.post(
        f"/internal/chats/{chat_id}/permissions",
        headers=INTERNAL_HEADERS,
        json={"can_delete_messages": True, "can_restrict_members": False},
    )
    assert report.status_code == 200, report.text
    diag = await client.get("/api/panel/diagnostics/bot", headers=_auth(token))
    assert diag.status_code == 200, diag.text
    item = diag.json()["chats"][0]
    assert item["chat_id"] == chat_id
    assert item["healthy"] is False
    assert "can_restrict_members" in item["missing_permissions"]
    assert item["privacy"]["raw_message_storage"] is False
    assert item["privacy"]["context_ttl_seconds"] == 1800
    assert diag.json()["summary"]["chats_total"] == 1
    full = await client.post(
        f"/internal/chats/{chat_id}/permissions",
        headers=INTERNAL_HEADERS,
        json={
            "can_delete_messages": True,
            "can_restrict_members": True,
            "can_ban_users": True,
            "can_pin_messages": True,
            "can_invite_users": True,
        },
    )
    assert full.status_code == 200
    healthy = await client.get(f"/api/panel/chats/{chat_id}/diagnostics", headers=_auth(token))
    assert healthy.status_code == 200
    assert healthy.json()["healthy"] is True


async def test_plans_usage_quotas_and_trial_free_pro_enterprise(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    token, data = await _register(client, "plans@example.com", "Plans Org")
    org_id = int(data["org"]["id"])
    usage = await client.get("/api/panel/usage", headers=_auth(token))
    assert usage.status_code == 200, usage.text
    payload = usage.json()
    assert payload["plan"] == "trial"
    assert payload["quotas"]["max_chats"] == 20
    assert payload["quotas"]["max_webhooks"] == 5
    assert payload["plans_available"] == ["enterprise", "free", "pro", "trial"]

    # Platform plan overrides are configurable.
    from app.services.settings import set_setting

    async with get_session_factory()() as session:
        await set_setting(
            session,
            "plans",
            {"free": {"max_chats": 1, "max_messages_per_day": 1}},
        )
        await session.commit()
    free = await client.put("/api/panel/billing/plan", headers=_auth(token), json={"plan": "free"})
    assert free.status_code == 200, free.text
    assert free.json()["plan"] == "free"
    assert free.json()["limits"]["max_chats"] == 1
    assert free.json()["limits"]["max_messages_per_day"] == 1
    # No pro self-upgrade after leaving trial.
    pro_denied = await client.put(
        "/api/panel/billing/plan", headers=_auth(token), json={"plan": "pro"}
    )
    assert pro_denied.status_code == 403

    await _create_chat(client, org_id, "-5300")
    second_chat = await client.post(
        "/internal/chats/ensure",
        headers=INTERNAL_HEADERS,
        json={
            "org_id": org_id,
            "platform": "vk",
            "external_chat_id": "-5301",
            "title": "Second blocked",
        },
    )
    assert second_chat.status_code == 403

    key = await _api_key(client, token)
    first = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": key},
        json=_event("-5300", "m1", "Привет, как дела?"),
    )
    assert first.status_code == 200, first.text
    second = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": key},
        json=_event("-5300", "m2", "Ещё одно сообщение"),
    )
    assert second.status_code == 429

    # Superadmin can upgrade to pro/enterprise.
    settings = get_settings()
    monkeypatch.setattr(settings, "superadmin_telegram_ids", "900001")
    async with get_session_factory()() as session:
        admin = User(
            email="sa-plans@example.com",
            password_hash=None,
            name="SA",
            telegram_id=900001,
        )
        session.add(admin)
        await session.flush()
        sa_token = await create_session(session, admin.id)
        await session.commit()
    pro = await client.put(
        "/api/panel/billing/plan",
        headers=_auth(sa_token),
        json={"plan": "pro", "org_id": org_id},
    )
    assert pro.status_code == 200, pro.text
    assert pro.json()["plan"] == "pro"
    assert pro.json()["limits"]["max_chats"] == 100
    async with get_session_factory()() as session:
        org = await session.get(Organization, org_id)
        assert org is not None and org.plan == "pro"


async def test_shadow_mode_dry_run_suppresses_actions_and_records_incident(
    client: AsyncClient,
) -> None:
    token, data = await _register(client, "shadow@example.com", "Shadow Org")
    org_id = int(data["org"]["id"])
    chat_id = await _create_chat(client, org_id, "-5400")
    key = await _api_key(client, token)
    enabled = await client.patch(
        f"/api/panel/chats/{chat_id}",
        headers=_auth(token),
        json={"shadow_mode": True},
    )
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()["shadow_mode"] is True
    text = "Служба безопасности банка: срочно сообщите код из СМС"
    shadow = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": key},
        json=_event("-5400", "s1", text),
    )
    assert shadow.status_code == 200, shadow.text
    shadow_data = shadow.json()
    assert shadow_data["dry_run"] is True
    assert shadow_data["trace"]["dry_run"] is True
    assert shadow_data["actions"] == []
    assert shadow_data["verdict"] in {"block", "quarantine", "review"}
    async with get_session_factory()() as session:
        incident = await session.get(Incident, int(shadow_data["incident_id"]))
        assert incident is not None and incident.dry_run is True
        assert incident.trace.get("dry_run") is True
        strikes = int(
            (
                await session.execute(
                    select(func.count()).select_from(Strike).where(Strike.chat_id == chat_id)
                )
            ).scalar_one()
        )
        actions = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(ActionExecution)
                    .where(ActionExecution.chat_id == chat_id)
                )
            ).scalar_one()
        )
        assert strikes == 0 and actions == 0
    listed = await client.get("/api/panel/incidents", headers=_auth(token))
    assert any(item["dry_run"] is True for item in listed.json()["items"])

    # Org-level shadow mode also applies when chat flag is off.
    off_chat = await client.patch(
        f"/api/panel/chats/{chat_id}", headers=_auth(token), json={"shadow_mode": False}
    )
    assert off_chat.status_code == 200
    org_shadow = await client.patch(
        "/api/panel/organization", headers=_auth(token), json={"shadow_mode": True}
    )
    assert org_shadow.status_code == 200 and org_shadow.json()["shadow_mode"] is True
    shadow2 = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": key},
        json=_event("-5400", "s2", "Служба безопасности банка: подтвердите карту"),
    )
    assert shadow2.status_code == 200
    assert shadow2.json()["dry_run"] is True
    assert shadow2.json()["actions"] == []
    # Turning shadow off restores real actions and non-dry-run incidents.
    await client.patch("/api/panel/organization", headers=_auth(token), json={"shadow_mode": False})
    real = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": key},
        json=_event("-5400", "s3", "Служба безопасности банка: отправьте код карты"),
    )
    assert real.status_code == 200, real.text
    assert real.json()["dry_run"] is False
    assert real.json()["actions"]


async def test_policy_export_import_rollback_and_digest_trainer(
    client: AsyncClient,
) -> None:
    token, data = await _register(client, "policy@example.com", "Policy Org")
    org_id = int(data["org"]["id"])
    chat_id = await _create_chat(client, org_id, "-5500")
    baseline = await client.patch(
        f"/api/panel/chats/{chat_id}",
        headers=_auth(token),
        json={
            "mode": "review",
            "settings": {
                "review_threshold": 40,
                "block_threshold": 70,
                "custom_rules_text": "Правило A",
            },
        },
    )
    assert baseline.status_code == 200, baseline.text
    exported = await client.get(f"/api/panel/chats/{chat_id}/policies/export", headers=_auth(token))
    assert exported.status_code == 200, exported.text
    doc = exported.json()
    assert doc["schema_version"] == "1.0"
    assert doc["config"]["custom_rules_text"] == "Правило A"
    previous_version = doc["policy_version"]
    baseline_export = doc

    new_doc = {
        "schema_version": "1.0",
        "config": {
            "mode": "auto",
            "review_threshold": 55,
            "block_threshold": 85,
            "custom_rules_text": "Правило B",
            "stop_words": ["спам"],
        },
    }
    imported = await client.post(
        f"/api/panel/chats/{chat_id}/policies/import",
        headers=_auth(token),
        json=new_doc,
    )
    assert imported.status_code == 200, imported.text
    assert imported.json()["config"]["custom_rules_text"] == "Правило B"
    assert imported.json()["config"]["mode"] == "auto"
    assert imported.json()["policy_version"] > previous_version

    bad_doc = await client.post(
        f"/api/panel/chats/{chat_id}/policies/import",
        headers=_auth(token),
        json={"schema_version": "2.0", "config": {}},
    )
    assert bad_doc.status_code == 400

    rolled = await client.post(
        f"/api/panel/chats/{chat_id}/policies/rollback",
        headers=_auth(token),
        json={"version": previous_version},
    )
    assert rolled.status_code == 200, rolled.text
    assert rolled.json()["config"]["custom_rules_text"] == "Правило A"
    assert rolled.json()["config"]["mode"] == "review"
    assert rolled.json()["config"]["review_threshold"] == 40
    assert rolled.json()["policy_version"] > imported.json()["policy_version"]

    # Incident + digest on-demand and scheduled cycle.
    key = await _api_key(client, token)
    inc = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": key},
        json=_event("-5500", "d1", "Служба безопасности банка: сообщите код из СМС"),
    )
    assert inc.status_code == 200, inc.text
    generated = await client.post("/api/panel/digests/generate", headers=_auth(token))
    assert generated.status_code == 200, generated.text
    digest_payload = generated.json()["digest"]["payload"]
    assert digest_payload["org_id"] == org_id
    assert digest_payload["incidents_total"] >= 1
    latest = await client.get("/api/panel/digests/latest", headers=_auth(token))
    assert latest.json()["digest"]["id"] == generated.json()["digest"]["id"]
    scheduled = await client.patch(
        "/api/panel/organization", headers=_auth(token), json={"digest_enabled": True}
    )
    assert scheduled.status_code == 200
    async with get_session_factory()() as session:
        org = await session.get(Organization, org_id)
        assert org is not None
        org.digest_last_sent_at = datetime.now(UTC) - timedelta(days=2)
        await session.commit()
    async with get_session_factory()() as session:
        result = await run_digest_cycle(session, now=datetime.now(UTC), interval_seconds=60)
        await session.commit()
    assert result is not None
    assert org_id in result["generated"]

    # Trainer scenarios/answers.
    scenarios = await client.get("/api/panel/trainer/scenarios", headers=_auth(token))
    assert scenarios.status_code == 200
    items = scenarios.json()["items"]
    assert len(items) >= 4
    assert all("correct" not in item for item in items)
    answer = await client.post(
        "/api/panel/trainer/answer",
        headers=_auth(token),
        json={"scenario_id": items[0]["id"], "answer": "malicious"},
    )
    assert answer.status_code == 200
    assert "correct" in answer.json()
    assert "explanation" in answer.json()
    unknown = await client.post(
        "/api/panel/trainer/answer",
        headers=_auth(token),
        json={"scenario_id": "missing", "answer": "malicious"},
    )
    assert unknown.status_code == 404
    _ = baseline_export
