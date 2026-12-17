"""Offline contracts: synthetic settings and rows, no application lifespan or database."""

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from fastapi import HTTPException
from sqlalchemy import Select
from starlette.requests import Request

from app.config import Settings
from app.core import security, session_security
from app.models.entities import AuditLog, Incident, Organization
from app.services import dsr_service, stats
from scripts import rotate_secrets


@pytest.mark.asyncio
async def test_dsr_reads_encrypted_fields_during_and_after_rotation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings.model_construct(encrypt_sensitive_data=True, secret_key_ring="fixture-old")
    monkeypatch.setattr(stats, "get_settings", lambda: settings)
    monkeypatch.setattr(security, "get_settings", lambda: settings)
    text = "Синтетический пример"
    details = {"labels": ["пример"], "count": 2}
    incident = Incident(
        id=1, org_id=7, platform_user_id="42", text=stats.protect_sensitive_text(text)
    )
    audit = AuditLog(id=2, org_id=7, details=stats.protect_audit_details(details))
    assert incident.text.startswith(stats.SENSITIVE_PREFIX)
    assert set(audit.details) == {"_encrypted"}

    rows = {Incident: [incident], AuditLog: [audit]}

    def result_for(statement: Select[Any]) -> Mock:
        result = Mock()
        entity = statement.column_descriptions[0]["entity"]
        result.scalars.return_value.all.return_value = rows.get(entity, [])
        result.all.return_value = []
        return result

    session = AsyncMock()
    session.get.return_value = Organization(id=7, name="Example")
    session.execute.side_effect = result_for

    async def check_exports() -> None:
        org = await dsr_service.export_org_data(session, 7)
        user = await dsr_service.export_platform_user_data(session, 7, "42")
        assert org["incidents"][0]["text"] == user["incidents"][0]["text"] == text
        assert org["audit"][0]["details"] == details

    settings.secret_key_ring = "fixture-new,fixture-old"
    await check_exports()
    engine = MagicMock()
    monkeypatch.setattr(rotate_secrets, "create_engine", lambda *a, **kw: engine)
    conn = engine.begin.return_value.__enter__.return_value
    writes: list[dict[str, Any]] = []

    def execute(statement: Any, params: dict[str, Any] | None = None) -> MagicMock:
        result = MagicMock()
        sql = str(statement)
        if sql.startswith("UPDATE"):
            assert params is not None
            writes.append(params)
            result.rowcount = 1
        elif "FROM incidents" in sql:
            assert statement.get_execution_options()["yield_per"] > 0
            result.__enter__.return_value = iter(
                [(1, "day1", incident.text), (3, "day1", text), (4, "day1", "enc:v1:invalid")]
            )
        elif "FROM audit_log" in sql:
            assert statement.get_execution_options()["yield_per"] > 0
            result.__enter__.return_value = iter(
                [
                    (2, "day2", json.dumps(audit.details)),
                    (5, "day2", json.dumps(details)),
                    (6, "day2", json.dumps({**audit.details, "extra": True})),
                ]
            )
        else:
            result.all.return_value = []
        return result

    conn.execute.side_effect = execute
    preview = rotate_secrets.rotate_all(dry_run=True, url="synthetic")
    assert not writes
    report = rotate_secrets.rotate_all(url="synthetic")
    assert report["rotated"] == preview["rotated"]
    counts = report["rotated"]
    assert isinstance(counts, dict)
    assert counts["incidents.text"] == counts["audit_log.details"] == 1
    assert [(w["id"], w["created"]) for w in writes] == [(1, "day1"), (2, "day2")]
    incident.text = writes[0]["value"]
    audit.details = json.loads(writes[1]["value"])
    assert incident.text.startswith(stats.SENSITIVE_PREFIX)
    assert set(audit.details) == {"_encrypted"}
    settings.secret_key_ring = "fixture-new"
    await check_exports()


def test_configured_spa_and_space_origins_for_browser_writes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings.model_construct(
        public_base_url="https://panel.example/",
        public_url="https://panel.example/",
        cors_origins="http://localhost:5173",
        space_allowed_origins="https://showcase.space.example/",
    )
    monkeypatch.setattr(session_security, "get_settings", lambda: settings)
    for origin in (
        "https://panel.example",
        "http://localhost:5173",
        "https://showcase.space.example",
    ):
        assert origin in settings.cors_origin_list
        request = Request(
            {"type": "http", "method": "POST", "headers": [(b"origin", origin.encode())]}
        )
        session_security.validate_request_origin(request, required=True)


def test_space_bearer_origins_do_not_authorize_cookie_writes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings.model_construct(
        cors_origins="*", space_allowed_origins="https://*.sea-ailab.ru,http://localhost:*"
    )
    monkeypatch.setattr(session_security, "get_settings", lambda: settings)
    for origin in ("https://a.b.sea-ailab.ru", "http://localhost:43981"):
        request = Request({"type": "http", "headers": [(b"origin", origin.encode())]})
        session_security.validate_request_origin(request, required=False)
        with pytest.raises(HTTPException) as exc:
            session_security.validate_request_origin(request, required=True)
        assert exc.value.status_code == 403
    for origin in (
        "null",
        "https://a.sea-ailab.ru.evil.org",
        "http://localhost:12.evil.org",
        "http://a.sea-ailab.ru",
        "https://a.sea-ailab.ru/path",
    ):
        request = Request({"type": "http", "headers": [(b"origin", origin.encode())]})
        with pytest.raises(HTTPException) as exc:
            session_security.validate_request_origin(request, required=False)
        assert exc.value.status_code == 403
