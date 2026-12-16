"""Exercise the real CLI against committed PostgreSQL data with disposable keys."""

import json
import os
import secrets
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, make_url, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.config import get_settings, verification_mode
from app.core.security import decrypt_secret, encrypt_secret
from app.db import sync_db_url
from app.models.entities import AuditLog, Base, Incident, Organization, PlatformSetting, Webhook
from app.services.stats import (
    SENSITIVE_PREFIX,
    protect_audit_details,
    protect_sensitive_text,
    reveal_audit_details,
    reveal_sensitive_text,
)

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "rotate_secrets.py"
ORG_FIELDS = tuple(c.name for c in Organization.__table__.columns if c.name.endswith("_enc"))
HOOK_FIELDS = ("secret_enc", "secret_secondary_enc")
PLATFORM_FIELDS = ("api_key_enc", "strong_api_key_enc")
N = 251  # Cross a server-side cursor batch boundary in both envelope scans.


def _run_cli(ring: str, *, dry_run: bool) -> dict[str, int]:
    cmd = [sys.executable, "-I", str(SCRIPT)]
    if dry_run:
        cmd.append("--dry-run")
    proc = subprocess.run(
        cmd, env={**os.environ, "SECRET_KEY_RING": ring}, capture_output=True, timeout=60
    )
    if proc.returncode or proc.stderr:
        pytest.fail(f"Rotation CLI failed or emitted diagnostics (exit {proc.returncode})")
    report = json.loads(proc.stdout)
    assert report["dry_run"] is dry_run
    return report["rotated"]


def _seed(session: Session) -> None:
    org = Organization(name="Rotation", slug="rotation")
    for field in ORG_FIELDS:
        setattr(org, field, encrypt_secret(field))
    session.add(org)
    session.flush()
    hook = Webhook(org_id=org.id, url="https://rotation.invalid")
    for field in HOOK_FIELDS:
        setattr(hook, field, encrypt_secret(field))
    session.add(hook)
    value = {field: encrypt_secret(field) for field in PLATFORM_FIELDS}
    session.add(PlatformSetting(key="llm", value={**value, "model": "offline"}))
    for i in range(N):
        session.add(Incident(org_id=org.id, text=protect_sensitive_text(f"пример {i}")))
        details = protect_audit_details({"index": i, "labels": ["пример"]})
        session.add(AuditLog(org_id=org.id, action="fixture", details=details))
    session.commit()


def _read(session: Session) -> list[str]:
    org = session.scalars(select(Organization)).one()
    hook = session.scalars(select(Webhook)).one()
    platform = session.scalars(select(PlatformSetting.value)).one()
    assert platform["model"] == "offline"
    tokens = []
    for row, fields in ((org, ORG_FIELDS), (hook, HOOK_FIELDS)):
        for field in fields:
            token = getattr(row, field)
            assert decrypt_secret(token) == field
            tokens.append(token)
    for field in PLATFORM_FIELDS:
        assert decrypt_secret(platform[field]) == field
        tokens.append(platform[field])
    texts = session.scalars(select(Incident.text).order_by(Incident.id)).all()
    audits = session.scalars(select(AuditLog.details).order_by(AuditLog.id)).all()
    assert len(texts) == len(audits) == N
    for i, (text, details) in enumerate(zip(texts, audits, strict=True)):
        assert text.startswith(SENSITIVE_PREFIX) and set(details) == {"_encrypted"}
        assert reveal_sensitive_text(text) == f"пример {i}"
        assert reveal_audit_details(details) == {"index": i, "labels": ["пример"]}
        tokens.extend((text.removeprefix(SENSITIVE_PREFIX), details["_encrypted"]))
    return tokens


def test_postgres_rotation_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    url = make_url(sync_db_url(os.environ["TEST_DATABASE_URL"]))
    if not (
        verification_mode()
        and url.drivername == "postgresql+psycopg"
        and url.host in {"localhost", "127.0.0.1", "::1"}
        and url.database == "chat_shield_verify"
        and not url.query
    ):
        pytest.skip("Requires local disposable chat_shield_verify")
    monkeypatch.setenv("DATABASE_URL", os.environ["TEST_DATABASE_URL"])
    settings = get_settings()
    a, b = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    monkeypatch.setattr(settings, "secret_key_ring", a)
    monkeypatch.setattr(settings, "encrypt_sensitive_data", True)
    engine = create_engine(url, poolclass=NullPool, hide_parameters=True)
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        _seed(session)
        before = _read(session)

    ring = f"{b},{a}"
    preview = _run_cli(ring, dry_run=True)
    settings.secret_key_ring = ring
    with Session(engine) as session:
        assert _read(session) == before
    counts = _run_cli(ring, dry_run=False)
    assert counts == preview
    assert counts["incidents.text"] == counts["audit_log.details"] == N
    assert sum(counts.values()) == len(before)

    settings.secret_key_ring = b
    assert not any(map(decrypt_secret, before))
    with Session(engine) as session:
        after = _read(session)
    settings.secret_key_ring = a
    assert not any(map(decrypt_secret, after))
