"""Offline provider contracts, quotas, cache layers and panel key controls."""

from datetime import timedelta
from importlib import import_module
from secrets import token_hex
from unittest.mock import AsyncMock

import httpx
import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import HTTPException
from sqlalchemy import create_engine, inspect
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import routes_panel as panel
from app.cache.base import MemoryCache
from app.core.events import MessageInfo, UserInfo
from app.core.security import decrypt_secret, encrypt_secret
from app.models.entities import AntivirusVerdict, Chat, Organization, User, utcnow
from app.services import antivirus as av
from app.services import media_policy
from app.services.panel_access import PanelAccess

DIGEST = "ab" * 32


def test_migration_cycle(monkeypatch: pytest.MonkeyPatch) -> None:
    migration = import_module("migrations.versions.0021_antivirus")
    assert migration.down_revision == "0020_advanced"
    with create_engine("sqlite://").begin() as conn:
        conn.exec_driver_sql("CREATE TABLE organizations (id INTEGER PRIMARY KEY)")
        monkeypatch.setattr(migration, "op", Operations(MigrationContext.configure(conn)))
        migration.upgrade()
        migration.upgrade()
        assert inspect(conn).get_indexes("antivirus_verdicts")
        migration.downgrade()
        assert not inspect(conn).has_table("antivirus_verdicts")
        assert len(inspect(conn).get_columns("organizations")) == 1
        migration.upgrade()
        assert inspect(conn).has_table("antivirus_verdicts")


@pytest.fixture
def org(monkeypatch: pytest.MonkeyPatch) -> Organization:
    cache = MemoryCache()
    monkeypatch.setattr(av, "get_cache", lambda: cache)
    monkeypatch.setattr(av, "verification_mode", lambda: False)
    monkeypatch.setattr(av.get_settings(), "virustotal_api_key", "")
    monkeypatch.setattr(av.get_settings(), "malwarebazaar_auth_key", "")
    monkeypatch.setattr(av, "_lookup", AsyncMock(side_effect=AssertionError("unexpected lookup")))
    return Organization(id=1, owner_user_id=7, status="approved", is_demo=False)


@pytest.fixture
def session() -> AsyncMock:
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = None
    return db


@pytest.mark.asyncio
async def test_hash_only_and_cache(
    org: Organization, session: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    lookup = AsyncMock(return_value=True)
    monkeypatch.setattr(av, "_lookup", lookup)
    assert await av.scan_hash(session, org, DIGEST.upper()) == "MalwareBazaar"
    assert await av.scan_hash(session, org, DIGEST) == "MalwareBazaar"
    lookup.assert_awaited_once_with("MalwareBazaar", DIGEST, "")
    session.scalar.assert_awaited_once()
    session.commit.assert_not_awaited()
    session.scalar.return_value = AntivirusVerdict(
        malicious=True, expires_at=utcnow() + timedelta(minutes=5)
    )
    assert await av.scan_hash(session, org, "f" * 64) == "MalwareBazaar"
    lookup.assert_awaited_once()


@pytest.mark.asyncio
async def test_invalid_or_ineligible(org: Organization, session: AsyncMock) -> None:
    for invalid in ("", DIGEST + "\n", "/" * 64, "path/to/file"):
        assert await av.scan_hash(session, org, invalid) is None
    org.status = "pending"
    assert await av.scan_hash(session, org, DIGEST) is None
    org.status, org.is_demo = "approved", True
    assert await av.scan_hash(session, org, DIGEST) is None
    session.scalar.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("byok", [False, True])
async def test_vt_budget_and_provider_specific_misses(
    org: Organization, session: AsyncMock, monkeypatch: pytest.MonkeyPatch, byok: bool
) -> None:
    managed, tenant = token_hex(32), token_hex(32)
    monkeypatch.setattr(av.get_settings(), "virustotal_api_key", managed)
    if byok:
        org.virustotal_api_key_enc = encrypt_secret(tenant)
    lookup = AsyncMock(side_effect=[False, TimeoutError(), True])
    monkeypatch.setattr(av, "_lookup", lookup)
    assert await av.scan_hash(session, org, DIGEST) is None
    assert await av.scan_hash(session, org, DIGEST) == "VirusTotal"
    assert lookup.await_count == 3
    lookup.assert_awaited_with("VirusTotal", DIGEST, tenant if byok else managed)
    lookup.side_effect = None
    lookup.return_value = False
    for i in range(5):
        assert await av.scan_hash(session, org, f"{i:064x}") is None
    assert sum(call.args[0] == "VirusTotal" for call in lookup.await_args_list) == 4


@pytest.mark.asyncio
async def test_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    key = token_hex(32)

    def handle(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            assert str(request.url) == "https://mb-api.abuse.ch/api/v1/"
            assert request.content.decode() == f"query=get_info&hash={DIGEST}"
            assert "x-apikey" not in request.headers
            data = {"query_status": "ok", "data": [{"sha256_hash": DIGEST}]}
            return httpx.Response(200, json=data)
        assert str(request.url) == f"https://www.virustotal.com/api/v3/files/{DIGEST}"
        assert not request.content and request.headers["x-apikey"] == key
        attrs = {"last_analysis_stats": {"malicious": 3}}
        return httpx.Response(
            200, json={"data": {"id": DIGEST, "type": "file", "attributes": attrs}}
        )

    client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(handle), **kw)
    )
    assert await av._lookup("MalwareBazaar", DIGEST, "") is True
    assert await av._lookup("VirusTotal", DIGEST, key) is True


@pytest.mark.parametrize("count", [0, 1, True, "12", None, -1])
def test_unconfirmed(count: object) -> None:
    attrs = {"last_analysis_stats": {"malicious": count, "suspicious": 15}}
    data = {"id": DIGEST, "type": "file", "attributes": attrs}
    assert not av._parse("VirusTotal", DIGEST, {"data": data})
    wrong = {"query_status": "ok", "data": [{"sha256_hash": "f" * 64}]}
    assert av._parse("MalwareBazaar", DIGEST, wrong) is None


@pytest.mark.asyncio
async def test_panel_key_lifecycle(
    org: Organization, session: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    session.get.return_value = org
    audit = AsyncMock()
    monkeypatch.setattr(panel, "audit", audit)
    key = token_hex(32)
    payload = panel.IntegrationsPayload(virustotal_api_key=key)
    editor = PanelAccess(User(id=4), org, "admin")
    with pytest.raises(HTTPException) as exc:
        await panel.put_integrations(payload, editor, session)
    assert exc.value.status_code == 403 and not org.virustotal_api_key_enc
    owner = PanelAccess(User(id=7), org, "owner")
    result = await panel.put_integrations(payload, owner, session)
    assert result["virustotal"] == {"key_configured": True}
    assert audit.await_args is not None
    assert key not in repr((payload, result, audit.await_args.kwargs))
    assert org.virustotal_api_key_enc != key
    assert decrypt_secret(org.virustotal_api_key_enc or "") == key
    director = PanelAccess(User(id=5), org, "chat_moderator", {1: 5})
    await panel.put_integrations(
        panel.IntegrationsPayload(virustotal_api_key=""), director, session
    )
    assert org.virustotal_api_key_enc is None


@pytest.mark.asyncio
async def test_media_policy_contract(
    org: Organization, session: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(media_policy, "media_plan", AsyncMock(return_value="hash"))
    monkeypatch.setattr(av, "_lookup", AsyncMock(return_value=True))
    event = media_policy.AdapterEvent.model_construct(
        user=UserInfo.model_construct(id="5"),
        message=MessageInfo.model_construct(),
        media=media_policy.MediaPayload(kind="hash", data=DIGEST),
    )
    result = await media_policy.inspect_media(session, Chat(id=3), org, event, MemoryCache())
    assert result == {"filter": "malware", "provider": "MalwareBazaar", "sha256": DIGEST}
