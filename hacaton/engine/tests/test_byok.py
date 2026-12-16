"""Offline provider tests with real panel sessions, RBAC and PostgreSQL persistence."""

import json
import secrets

import httpx
import pytest
from sqlalchemy import select

from app.config import get_settings
from app.core.security import decrypt_secret, rotate_secret
from app.db import get_session_factory
from app.models.entities import AuditLog, Chat, ChatRank, Membership, Organization, User
from app.services import byok, llm_client
from app.services.auth_service import create_session
from app.services.settings import get_llm_config

PATH = "/api/panel/byok"
SETTINGS = {"provider": "openai", "text_model": "gpt-4o-mini"}


async def owner(tg: int = 18001, status: str = "approved") -> tuple[int, dict[str, str]]:
    async with get_session_factory().begin() as session:
        user = User(name="Owner", telegram_id=tg)
        session.add(user)
        await session.flush()
        org = Organization(
            name="Test",
            slug=f"byok-{tg}",
            owner_user_id=user.id,
            status=status,
            is_demo=status == "demo",
        )
        session.add(org)
        await session.flush()
        session.add(Membership(user_id=user.id, org_id=org.id, role="owner"))
        token = await create_session(session, user.id)
        return org.id, {"Authorization": f"Bearer {token}"}


async def test_lifecycle_and_rotation(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    old, new = secrets.token_hex(32), secrets.token_hex(32)
    monkeypatch.setattr(get_settings(), "secret_key_ring", old)
    org_id, auth = await owner()
    _, other = await owner(18002)
    key = secrets.token_hex(28)
    assert (await client.put(PATH, headers=auth, json=SETTINGS)).status_code == 422
    payload = dict(SETTINGS, vision_model="vision-v1", stt_model="whisper-1", api_key=key)
    saved = await client.put(PATH, headers=auth, json=payload)
    assert saved.status_code == 200 and saved.json()["key_masked"] == "••••••••"
    assert saved.json() == (await client.get(PATH, headers=auth)).json()
    assert not (await client.get(PATH, headers=other)).json()["configured"]
    async with get_session_factory()() as session:
        org = await session.get(Organization, org_id)
        assert org and org.byok_key_enc
        enc = org.byok_key_enc
        assert key not in enc and decrypt_secret(enc) == key
        assert org.llm_api_key_enc is None
        cfg = await get_llm_config(session, org_id)
        assert cfg.vision_model == "vision-v1" and cfg.stt_model == "whisper-1"
        assert cfg.api_key == key and cfg.is_byok and key not in repr(cfg)
        assert (await get_llm_config(session)).api_key != key
    effective = await client.get("/api/panel/llm", headers=auth)
    assert effective.status_code == 200
    for response in [effective, saved]:
        assert key not in response.text and enc not in response.text
    monkeypatch.setattr(get_settings(), "secret_key_ring", f"{new},{old}")
    rotated = rotate_secret(enc)
    assert rotated and rotated != enc
    updated = await client.put(PATH, headers=auth, json=dict(SETTINGS, text_model="new-model"))
    assert updated.json()["text_model"] == "new-model" and updated.json()["stt_model"] is None
    monkeypatch.setattr(get_settings(), "secret_key_ring", new)
    assert not decrypt_secret(enc) and decrypt_secret(rotated) == key
    async with get_session_factory()() as session:
        assert (await get_llm_config(session, org_id)).api_key == key
    replacement = secrets.token_hex(28)
    changed = await client.put(PATH, headers=auth, json={**SETTINGS, "api_key": replacement})
    assert changed.status_code == 200 and replacement not in changed.text
    async with get_session_factory()() as session:
        assert (await get_llm_config(session, org_id)).api_key == replacement
    deleted = await client.delete(PATH, headers=auth)
    assert deleted.status_code == 200 and not deleted.json()["configured"]
    async with get_session_factory()() as session:
        org = await session.get(Organization, org_id)
        assert org and not org.byok_key_enc and not org.byok_provider and not org.byok_text_model
        assert not (await get_llm_config(session, org_id)).is_byok
        logs = list(await session.scalars(select(AuditLog)))
        assert [row.action for row in logs].count("byok.save") == 3
        assert all(
            key not in str(row.details) and replacement not in str(row.details) for row in logs
        )


async def test_errors_never_echo_inputs(client: httpx.AsyncClient) -> None:
    _, auth = await owner()
    key = secrets.token_hex(22)
    for data in [
        dict(SETTINGS, api_key=[key]),
        dict(SETTINGS, api_key=key, org_id=33),
        dict(SETTINGS, api_key=key, text_model=key),
        dict(SETTINGS, api_key=key, provider=key),
        dict(SETTINGS, api_key=key, base_url="https://example.invalid"),
        dict(SETTINGS, api_key=key + "\n"),
        dict(SETTINGS, api_key=key, stt_model="a" * 121),
        [key],
    ]:
        for path, method in [(PATH, "PUT"), (PATH + "/test", "POST")]:
            resp = await client.request(method, path, headers=auth, json=data)
            assert resp.status_code == 422 and key not in resp.text
    malformed = await client.put(
        PATH,
        headers={**auth, "Content-Type": "application/json"},
        content=json.dumps({"api_key": key})[:-2],
    )
    assert malformed.status_code == 422 and key not in malformed.text
    assert not (await client.get(PATH, headers=auth)).json()["configured"]


async def test_probe_masking_and_provider_binding(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _, auth = await owner()
    key = secrets.token_hex(24)
    monkeypatch.setattr(byok, "validate_llm_base_url", lambda url: url)
    seen: list[httpx.Request] = []

    async def transport(self: object, request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if len(seen) == 1:
            return httpx.Response(200, json={"data": [], "secret": key})
        if len(seen) == 2:
            return httpx.Response(401, text=key)
        if len(seen) == 3:
            return httpx.Response(302, headers={"Location": "https://example.invalid"})
        raise httpx.ConnectError(key)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", transport)
    payload = dict(SETTINGS, api_key=key)
    tested = await client.post(PATH + "/test", headers=auth, json=payload)
    assert tested.json() == {"ok": True}
    assert not (await client.get(PATH, headers=auth)).json()["configured"]
    assert (await client.put(PATH, headers=auth, json=payload)).status_code == 200
    for method, path in [("PUT", PATH), ("POST", PATH + "/test")]:
        resp = await client.request(
            method, path, headers=auth, json=dict(SETTINGS, provider="openrouter")
        )
        assert resp.status_code == 422
    for _ in range(3):
        resp = await client.post(PATH + "/test", headers=auth, json={})
        assert resp.json() == {"ok": False}
    assert len(seen) == 4 and key not in caplog.text
    assert all(
        r.url.host == "api.openai.com" and r.headers["Authorization"] == f"Bearer {key}"
        for r in seen
    )


async def test_access_and_superadmin(client: httpx.AsyncClient, admin_telegram_id: int) -> None:
    org_id, auth = await owner()
    _, admin = await owner(admin_telegram_id)
    _, pending = await owner(18002, "pending")
    _, demo = await owner(18003, "demo")
    async with get_session_factory().begin() as session:
        org = await session.get(Organization, org_id)
        assert org
        chat = Chat(org_id=org_id, external_id="-909")
        session.add(chat)
        await session.flush()
        accounts = []
        for i, rank in enumerate(["helper", "moderator", "senior", "admin", "director"]):
            user = User(telegram_id=19000 + i, name=rank)
            session.add(user)
            await session.flush()
            session.add(
                ChatRank(
                    chat_id=chat.id,
                    platform_user_id=str(user.telegram_id),
                    rank=rank,
                    panel_owner_id=org.owner_user_id,
                    panel_rank=rank,
                )
            )
            token = await create_session(session, user.id)
            accounts.append({"Authorization": f"Bearer {token}"})
    payload = {**SETTINGS, "api_key": secrets.token_hex(24)}
    director = accounts.pop()
    assert (await client.put(PATH, headers=director, json=payload)).status_code == 200
    assert (await client.get(PATH)).status_code == 401
    for headers in [pending, demo, *accounts]:
        for method, url in [
            ("GET", PATH),
            ("PUT", PATH),
            ("DELETE", PATH),
            ("POST", PATH + "/test"),
        ]:
            assert (
                await client.request(method, url, headers=headers, json=payload)
            ).status_code == 403
    url = f"/api/panel/admin/organizations/{org_id}/byok"
    assert (await client.delete(url, headers=auth)).status_code == 403
    inspection = await client.get(url, headers=admin)
    assert inspection.json() == (await client.get(PATH, headers=auth)).json()
    assert inspection.json()["configured"] and payload["api_key"] not in inspection.text
    assert (await client.delete(url, headers=admin)).status_code == 200
    assert not (await client.get(PATH, headers=director)).json()["configured"]


async def test_real_org_check_and_closed_fallback(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    org_id, auth = await owner()
    key = secrets.token_hex(24)
    monkeypatch.setattr(get_settings(), "llm_api_key", secrets.token_hex(24))
    monkeypatch.setattr(get_settings(), "llm_provider", "openai")
    monkeypatch.setattr(get_settings(), "llm_strong_base_url", "https://example.invalid")
    monkeypatch.setattr(get_settings(), "llm_strong_model", "managed")
    monkeypatch.setattr(llm_client, "validate_llm_base_url", lambda url, **kwargs: url)
    seen: list[httpx.Request] = []

    async def transport(self: object, request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if len(seen) > 1:
            return httpx.Response(401, text=key)
        result = {"verdict": "review", "risk_score": 50, "category": "RULES", "explanation": key}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(result)}}]})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", transport)
    assert (
        await client.put(PATH, headers=auth, json=dict(SETTINGS, api_key=key))
    ).status_code == 200
    for i in range(2):
        resp = await client.post(
            "/api/panel/playground/check",
            headers=auth,
            json={
                "text": f"Привет, как дела? {i}",
                "rules_text": "Не обсуждать футбол",
                "review_threshold": 0,
                "block_threshold": 100,
            },
        )
        assert resp.status_code == 200 and key not in resp.text
        assert resp.json()["llm_called"] is (i == 0)
        assert resp.json()["llm_tier"] == "strong"
    assert len(seen) == 2
    for req in seen:
        assert req.url.host == "api.openai.com" and req.headers["Authorization"] == f"Bearer {key}"
        assert json.loads(req.content)["model"] == SETTINGS["text_model"]
    async with get_session_factory()() as session:
        org = await session.get(Organization, org_id)
        assert org
        monkeypatch.setattr(get_settings(), "llm_provider", "disabled")
        assert not (await get_llm_config(session, org_id)).enabled
        monkeypatch.setattr(get_settings(), "llm_provider", "openai")
        org.byok_key_enc = "corrupt"
        cfg = await get_llm_config(session, org_id)
        assert not cfg.enabled and not cfg.api_key and not cfg.for_tier("strong").api_key
        org.byok_key_enc = org.byok_provider = None
        org.llm_base_url = "https://example.invalid/custom"
        assert not (await get_llm_config(session, org_id)).api_key
