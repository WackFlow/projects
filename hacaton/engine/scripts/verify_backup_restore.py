"""Проверка резервной копии: pg_dump -> изолированный restore -> сверка схемы и строк.

Опциональное шифрование дампа: задайте BACKUP_ENCRYPTION_KEY (Fernet key) — файл
дампа будет зашифрован и расшифрован только в памяти перед restore.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

import psycopg
from cryptography.fernet import Fernet, InvalidToken
from psycopg import sql


@dataclass(frozen=True, slots=True)
class PgTarget:
    host: str
    port: int
    user: str
    password: str
    dbname: str

    def pg_env(self) -> dict[str, str]:
        env = os.environ.copy()
        env["PGHOST"] = self.host
        env["PGPORT"] = str(self.port)
        env["PGUSER"] = self.user
        env["PGDATABASE"] = self.dbname
        if self.password:
            env["PGPASSWORD"] = self.password
        else:
            env.pop("PGPASSWORD", None)
        return env

    def connect_kwargs(self) -> dict[str, Any]:
        return {
            "host": self.host,
            "port": self.port,
            "user": self.user,
            "password": self.password or None,
            "dbname": self.dbname,
            "connect_timeout": 10,
        }


def parse_pg_url(url: str) -> PgTarget:
    raw = (url or "").strip()
    if raw.startswith("postgresql+asyncpg://"):
        raw = raw.replace("postgresql+asyncpg://", "postgresql://", 1)
    elif raw.startswith("postgresql+psycopg://"):
        raw = raw.replace("postgresql+psycopg://", "postgresql://", 1)
    elif raw.startswith("postgres://"):
        raw = raw.replace("postgres://", "postgresql://", 1)
    parts = urlsplit(raw)
    if parts.scheme != "postgresql":
        raise ValueError("Ожидается PostgreSQL URL")
    dbname = unquote(parts.path.lstrip("/"))
    if not dbname:
        raise ValueError("В PostgreSQL URL не указано имя БД")
    return PgTarget(
        host=parts.hostname or "localhost",
        port=parts.port or 5432,
        user=unquote(parts.username or "postgres"),
        password=unquote(parts.password or ""),
        dbname=dbname,
    )


def with_dbname(target: PgTarget, dbname: str) -> PgTarget:
    return PgTarget(
        host=target.host,
        port=target.port,
        user=target.user,
        password=target.password,
        dbname=dbname,
    )


def encrypt_dump_bytes(data: bytes, key: str) -> bytes:
    return Fernet(key.encode("utf-8")).encrypt(data)


def decrypt_dump_bytes(data: bytes, key: str) -> bytes:
    try:
        return Fernet(key.encode("utf-8")).decrypt(data)
    except (ValueError, InvalidToken) as exc:
        raise ValueError("BACKUP_ENCRYPTION_KEY не подходит к зашифрованному дампу") from exc


def _binary(name: str) -> str:
    found = shutil.which(name)
    if not found:
        raise RuntimeError(f"Не найден {name} в PATH")
    return found


def _run_pg_dump(source: PgTarget) -> bytes:
    command = [
        _binary("pg_dump"),
        "--host",
        source.host,
        "--port",
        str(source.port),
        "--username",
        source.user,
        "--dbname",
        source.dbname,
        "--no-owner",
        "--no-privileges",
        "--format=plain",
    ]
    result = subprocess.run(command, env=source.pg_env(), capture_output=True, timeout=600)
    if result.returncode != 0:
        raise RuntimeError(f"pg_dump завершился с кодом {result.returncode}")
    return result.stdout


def _maintenance_target(target: PgTarget) -> PgTarget:
    return with_dbname(target, "postgres")


def _create_database(target: PgTarget, dbname: str) -> None:
    with psycopg.connect(**_maintenance_target(target).connect_kwargs(), autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(dbname)))


def _drop_database(target: PgTarget, dbname: str) -> None:
    with psycopg.connect(**_maintenance_target(target).connect_kwargs(), autocommit=True) as conn:
        conn.execute(
            sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(dbname))
        )


def _restore_dump(target: PgTarget, dump_sql: bytes) -> None:
    command = [
        _binary("psql"),
        "-X",
        "--host",
        target.host,
        "--port",
        str(target.port),
        "--username",
        target.user,
        "--dbname",
        target.dbname,
        "--set",
        "ON_ERROR_STOP=1",
        "--quiet",
        "--file",
        "-",
    ]
    result = subprocess.run(
        command,
        input=dump_sql,
        env=target.pg_env(),
        capture_output=True,
        timeout=900,
    )
    if result.returncode != 0:
        raise RuntimeError(f"psql restore завершился с кодом {result.returncode}")


def _schema_signature(target: PgTarget) -> list[tuple[str, str, str, str]]:
    with psycopg.connect(**target.connect_kwargs()) as conn:
        rows = conn.execute(
            """
            SELECT table_name, column_name, data_type, is_nullable
            FROM information_schema.columns
            WHERE table_schema = 'public'
            ORDER BY table_name, ordinal_position
            """
        ).fetchall()
    return [(str(a), str(b), str(c), str(d)) for a, b, c, d in rows]


def _tables(target: PgTarget) -> list[str]:
    with psycopg.connect(**target.connect_kwargs()) as conn:
        rows = conn.execute(
            """
            SELECT table_name
            FROM information_schema.tables
            WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
            ORDER BY table_name
            """
        ).fetchall()
    return [str(row[0]) for row in rows]


def _alembic_versions(target: PgTarget) -> list[str] | None:
    with psycopg.connect(**target.connect_kwargs()) as conn:
        exists = conn.execute("SELECT to_regclass('public.alembic_version') IS NOT NULL").fetchone()
        if not exists or not exists[0]:
            return None
        rows = conn.execute(
            "SELECT version_num FROM alembic_version ORDER BY version_num"
        ).fetchall()
    return [str(row[0]) for row in rows]


def _row_counts(target: PgTarget, tables: list[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    with psycopg.connect(**target.connect_kwargs()) as conn:
        for table in tables:
            row = conn.execute(
                sql.SQL("SELECT count(*) FROM {}.{}").format(
                    sql.Identifier("public"), sql.Identifier(table)
                )
            ).fetchone()
            counts[table] = int(row[0]) if row else 0
    return counts


def run_verify(
    *,
    source_url: str,
    target_db: str | None = None,
    backup_file: str | None = None,
    keep_restore: bool = False,
    encryption_key: str | None = None,
) -> dict[str, Any]:
    source = parse_pg_url(source_url)
    target_name = target_db or f"easycontur_rv_{uuid.uuid4().hex}"
    if target_name == source.dbname:
        raise ValueError("Целевая БД restore должна отличаться от исходной")
    if len(target_name.encode()) > 63 or not target_name.replace("_", "").isalnum():
        raise ValueError("Имя целевой БД должно содержать только буквы, цифры и _")
    target = with_dbname(source, target_name)
    temp_dir = Path(tempfile.mkdtemp(prefix="easycontur_backup_verify_"))
    dump_path = (
        Path(backup_file)
        if backup_file
        else temp_dir / ("backup.sql.fernet" if encryption_key else "backup.sql")
    )
    restored = False
    try:
        dump_path.parent.mkdir(parents=True, exist_ok=True)
        raw_dump = _run_pg_dump(source)
        if encryption_key:
            raw_dump = encrypt_dump_bytes(raw_dump, encryption_key)
        with dump_path.open("xb") as stream:
            stream.write(raw_dump)
        del raw_dump
        plain_dump = dump_path.read_bytes()
        if encryption_key:
            plain_dump = decrypt_dump_bytes(plain_dump, encryption_key)
        _create_database(target, target_name)
        restored = True
        _restore_dump(target, plain_dump)

        source_schema = _schema_signature(source)
        target_schema = _schema_signature(target)
        if source_schema != target_schema:
            raise RuntimeError(
                "Схема восстановленной БД не совпадает с исходной "
                f"(колонок: {len(source_schema)} vs {len(target_schema)})"
            )
        source_versions = _alembic_versions(source)
        target_versions = _alembic_versions(target)
        if source_versions != target_versions:
            raise RuntimeError(
                f"Alembic версии не совпадают: {source_versions!r} vs {target_versions!r}"
            )
        tables = _tables(source)
        target_tables = _tables(target)
        if tables != target_tables:
            raise RuntimeError("Список таблиц восстановленной БД не совпадает")
        source_counts = _row_counts(source, tables)
        target_counts = _row_counts(target, tables)
        mismatched = {
            table: {"source": source_counts[table], "restore": target_counts[table]}
            for table in tables
            if source_counts[table] != target_counts[table]
        }
        if mismatched:
            raise RuntimeError(f"Количество строк не совпадает: {mismatched}")
        return {
            "ok": True,
            "source_db": source.dbname,
            "restore_db": target_name,
            "backup_file": str(dump_path),
            "encrypted": bool(encryption_key),
            "tables_checked": len(tables),
            "columns_checked": len(source_schema),
            "rows_checked": sum(source_counts.values()),
            "alembic_versions": source_versions,
            "kept_restore": keep_restore,
        }
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
        if restored and not keep_restore:
            _drop_database(target, target_name)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source-url",
        default=os.getenv("DATABASE_URL", ""),
        help="PostgreSQL URL источника (по умолчанию DATABASE_URL)",
    )
    parser.add_argument("--target-db", default="")
    parser.add_argument("--backup-file", default="")
    parser.add_argument("--keep-restore", action="store_true")
    args = parser.parse_args()
    if not args.source_url:
        raise SystemExit("Укажите --source-url или DATABASE_URL")
    key = os.getenv("BACKUP_ENCRYPTION_KEY") or None
    result = run_verify(
        source_url=args.source_url,
        target_db=args.target_db or None,
        backup_file=args.backup_file or None,
        keep_restore=args.keep_restore,
        encryption_key=key,
    )
    if not args.backup_file:
        result["backup_file"] = "(temporary, removed after verification)"
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
