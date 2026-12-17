"""Ротация Fernet-секретов БД при смене primary-ключа ключницы.

Перед запуском задайте SECRET_KEY_RING — новый ключ первым (primary), старые
после него через запятую. Скрипт перешифрует известные *_enc колонки и
зашифрованные поля инцидентов и аудита; --dry-run только считает кандидатов.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from sqlalchemy import Connection, create_engine, text
from sqlalchemy.pool import NullPool

ENGINE_ROOT = Path(__file__).resolve().parents[1]
if str(ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(ENGINE_ROOT))

from app.config import get_settings, verification_mode  # noqa: E402
from app.core.security import rotate_secret  # noqa: E402
from app.db import sync_db_url  # noqa: E402
from app.services.stats import SENSITIVE_PREFIX  # noqa: E402

ENCRYPTED_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("organizations", "id", "llm_api_key_enc"),
    ("organizations", "id", "byok_key_enc"),
    ("organizations", "id", "llm_strong_api_key_enc"),
    ("organizations", "id", "vk_group_token_enc"),
    ("organizations", "id", "vk_callback_secret_enc"),
    ("organizations", "id", "vk_confirmation_code_enc"),
    ("organizations", "id", "max_bot_token_enc"),
    ("organizations", "id", "virustotal_api_key_enc"),
    ("organizations", "id", "tgstat_api_key_enc"),
    ("webhooks", "id", "secret_enc"),
    ("webhooks", "id", "secret_secondary_enc"),
    ("chat_settings", "chat_id", "lols_api_key_enc"),
    ("users", "id", "totp_secret_enc"),
)


def _database_url() -> str:
    url = os.getenv("DATABASE_URL")
    if not url:
        if verification_mode():
            raise RuntimeError("DATABASE_URL must be set explicitly during verification")
        url = get_settings().database_url
    return sync_db_url(url)


def _rotate_envelopes(conn: Connection, *, dry_run: bool) -> dict[str, int]:
    # Stream a fixed snapshot per table; match both partition keys and the original
    # stored value so a concurrent edit cannot be overwritten by a stale rotation.
    counts = {"incidents.text": 0, "audit_log.details": 0}
    incidents = text(
        "SELECT id, created_at, text FROM incidents WHERE text LIKE :pattern"
    ).execution_options(yield_per=250)
    update_incident = text(
        "UPDATE incidents SET text = :value "
        "WHERE id = :id AND created_at = :created AND text = :original"
    )
    with conn.execute(incidents, {"pattern": SENSITIVE_PREFIX + "%"}) as rows:
        for row_id, created, original in rows:
            if not isinstance(original, str) or not original.startswith(SENSITIVE_PREFIX):
                continue
            token = original.removeprefix(SENSITIVE_PREFIX)
            rotated = rotate_secret(token) if token.isascii() else ""
            if not rotated or rotated == token:
                continue
            if dry_run:
                counts["incidents.text"] += 1
                continue
            result = conn.execute(
                update_incident,
                {
                    "id": row_id,
                    "created": created,
                    "original": original,
                    "value": SENSITIVE_PREFIX + rotated,
                },
            )
            counts["incidents.text"] += result.rowcount

    audits = text(
        "SELECT id, created_at, CAST(details AS text) FROM audit_log "
        "WHERE (details ->> '_encrypted') IS NOT NULL"
    ).execution_options(yield_per=250)
    update_audit = text(
        "UPDATE audit_log SET details = CAST(:value AS json) "
        "WHERE id = :id AND created_at = :created AND CAST(details AS text) = :original"
    )
    with conn.execute(audits) as rows:
        for row_id, created, original in rows:
            details = json.loads(original)
            if not isinstance(details, dict) or set(details) != {"_encrypted"}:
                continue
            token = details["_encrypted"]
            if not isinstance(token, str) or not token.isascii():
                continue
            rotated = rotate_secret(token)
            if not rotated or rotated == token:
                continue
            if dry_run:
                counts["audit_log.details"] += 1
                continue
            result = conn.execute(
                update_audit,
                {
                    "id": row_id,
                    "created": created,
                    "original": original,
                    "value": json.dumps({"_encrypted": rotated}),
                },
            )
            counts["audit_log.details"] += result.rowcount
    return counts


def rotate_all(*, dry_run: bool = False, url: str | None = None) -> dict[str, object]:
    engine = create_engine(url or _database_url(), poolclass=NullPool, hide_parameters=True)
    stats: dict[str, int] = {}
    try:
        with engine.begin() as conn:
            for table, pk, column in ENCRYPTED_COLUMNS:
                rows = conn.execute(
                    text(
                        f'SELECT "{pk}", "{column}" FROM "{table}" '
                        f'WHERE "{column}" IS NOT NULL AND "{column}" <> \'\''
                    )
                ).all()
                rotated = 0
                for row_id, value in rows:
                    new_value = rotate_secret(str(value))
                    if not new_value or new_value == value:
                        continue
                    rotated += 1
                    if not dry_run:
                        conn.execute(
                            text(f'UPDATE "{table}" SET "{column}" = :value WHERE "{pk}" = :pk'),
                            {"value": new_value, "pk": row_id},
                        )
                stats[f"{table}.{column}"] = rotated
            rows = conn.execute(
                text("SELECT key, value FROM platform_settings WHERE key = 'llm'")
            ).all()
            fields = ("api_key_enc", "strong_api_key_enc")
            for field in fields:
                stats[f"platform_settings.llm.{field}"] = 0
            for key, value in rows:
                if not isinstance(value, dict):
                    continue
                new_value = dict(value)
                for field in fields:
                    enc = value.get(field)
                    if not isinstance(enc, str) or not enc:
                        continue
                    rotated_value = rotate_secret(enc)
                    if rotated_value and rotated_value != enc:
                        stats[f"platform_settings.llm.{field}"] += 1
                        new_value[field] = rotated_value
                if not dry_run and new_value != value:
                    conn.execute(
                        text(
                            "UPDATE platform_settings SET value = CAST(:value AS json) WHERE key = :key"
                        ),
                        {"value": json.dumps(new_value, ensure_ascii=False), "key": key},
                    )
            stats.update(_rotate_envelopes(conn, dry_run=dry_run))
    finally:
        engine.dispose()
    return {"dry_run": dry_run, "rotated": stats}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Rotate encrypted DB secrets to primary key")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    result = rotate_all(dry_run=args.dry_run)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
