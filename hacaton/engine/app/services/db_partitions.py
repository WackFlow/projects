"""Monthly PostgreSQL range partitions for high-volume tables.

The ORM keeps mapping ``id`` as the identity column while PostgreSQL stores a
composite primary key ``(id, <partition_key>)`` as required for partitioned
tables.  This module contains the SQL primitives shared by Alembic migrations,
the maintenance scheduler and ``scripts/db_maintenance.py``.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

PARTITION_KEY_COLUMNS: dict[str, str] = {
    "incidents": "created_at",
    "action_executions": "created_at",
    "audit_log": "created_at",
    "webhook_deliveries": "created_at",
    "audience_events": "created_at",
}
PARTITIONED_TABLES: tuple[str, ...] = tuple(PARTITION_KEY_COLUMNS)
_IDENTIFIER_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
_PARTITION_NAME_RE = re.compile(r"^(?P<table>[a-z_][a-z0-9_]*)_(?P<year>\d{4})_(?P<month>\d{2})$")


def validate_identifier(name: str) -> str:
    if not _IDENTIFIER_RE.match(name):
        raise ValueError(f"Unsafe SQL identifier: {name!r}")
    return name


def month_start(moment: datetime | None = None) -> datetime:
    value = moment or datetime.now(UTC)
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    value = value.astimezone(UTC)
    return value.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def add_months(moment: datetime, delta: int) -> datetime:
    total = moment.year * 12 + (moment.month - 1) + int(delta)
    year, month_index = divmod(total, 12)
    return moment.replace(year=year, month=month_index + 1, day=1)


def month_bounds(
    now: datetime | None = None,
    *,
    months_back: int = 1,
    months_ahead: int = 3,
) -> list[datetime]:
    current = month_start(now)
    back = max(0, int(months_back))
    ahead = max(0, int(months_ahead))
    return [add_months(current, offset) for offset in range(-back, ahead + 1)]


def partition_name(table: str, month: datetime) -> str:
    validate_identifier(table)
    return f"{table}_{month.strftime('%Y_%m')}"


def partition_bounds(month: datetime) -> tuple[str, str]:
    start = month_start(month)
    end = add_months(start, 1)
    return start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")


def create_partition_sql(table: str, month: datetime) -> str:
    name = validate_identifier(partition_name(table, month))
    start, end = partition_bounds(month)
    key = PARTITION_KEY_COLUMNS[table]
    validate_identifier(key)
    return (
        f'CREATE TABLE IF NOT EXISTS "{name}" PARTITION OF "{table}" '
        f"FOR VALUES FROM ('{start}') TO ('{end}')"
    )


def drop_partition_sql(partition: str) -> str:
    return f'DROP TABLE IF EXISTS "{validate_identifier(partition)}"'


def _parse_partition_month(table: str, name: str) -> datetime | None:
    match = _PARTITION_NAME_RE.match(name)
    if match is None or match.group("table") != table:
        return None
    month = int(match.group("month"))
    if not 1 <= month <= 12:
        return None
    return datetime(int(match.group("year")), month, 1, tzinfo=UTC)


def table_is_partitioned(conn: Connection, table: str) -> bool:
    return bool(
        conn.execute(
            text(
                "SELECT EXISTS ("
                "SELECT 1 FROM pg_class c "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "JOIN pg_partitioned_table pt ON pt.partrelid = c.oid "
                "WHERE n.nspname = current_schema() AND c.relname = :table"
                ")"
            ),
            {"table": table},
        ).scalar()
    )


def list_partitions_sync(conn: Connection, table: str) -> list[str]:
    if not table_is_partitioned(conn, table):
        return []
    rows = conn.execute(
        text(
            "SELECT child.relname "
            "FROM pg_inherits i "
            "JOIN pg_class parent ON parent.oid = i.inhparent "
            "JOIN pg_class child ON child.oid = i.inhrelid "
            "JOIN pg_namespace n ON n.oid = parent.relnamespace "
            "WHERE n.nspname = current_schema() AND parent.relname = :table "
            "ORDER BY child.relname"
        ),
        {"table": table},
    ).all()
    return [str(row[0]) for row in rows]


def provision_partitions_sync(
    conn: Connection,
    table: str,
    *,
    now: datetime | None = None,
    months_back: int = 1,
    months_ahead: int = 3,
) -> list[str]:
    if not table_is_partitioned(conn, table):
        return []
    existing = set(list_partitions_sync(conn, table))
    created: list[str] = []
    for month in month_bounds(now, months_back=months_back, months_ahead=months_ahead):
        name = partition_name(table, month)
        if name in existing:
            continue
        conn.execute(text(create_partition_sql(table, month)))
        created.append(name)
    return created


def prune_partitions_sync(
    conn: Connection,
    table: str,
    *,
    retention_months: int = 12,
    now: datetime | None = None,
) -> list[str]:
    if not table_is_partitioned(conn, table):
        return []
    keep = max(1, int(retention_months))
    cutoff_month = add_months(month_start(now), -keep)
    dropped: list[str] = []
    for name in list_partitions_sync(conn, table):
        month = _parse_partition_month(table, name)
        if month is None:
            continue
        if add_months(month, 1) <= cutoff_month:
            conn.execute(text(drop_partition_sql(name)))
            dropped.append(name)
    return dropped


async def _async_is_partitioned(session: Any, table: str) -> bool:
    return bool(
        await session.scalar(
            text(
                "SELECT EXISTS ("
                "SELECT 1 FROM pg_class c "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "JOIN pg_partitioned_table pt ON pt.partrelid = c.oid "
                "WHERE n.nspname = current_schema() AND c.relname = :table"
                ")"
            ),
            {"table": table},
        )
    )


async def list_partitions_async(session: Any, table: str) -> list[str]:
    if not await _async_is_partitioned(session, table):
        return []
    rows = (
        await session.execute(
            text(
                "SELECT child.relname "
                "FROM pg_inherits i "
                "JOIN pg_class parent ON parent.oid = i.inhparent "
                "JOIN pg_class child ON child.oid = i.inhrelid "
                "JOIN pg_namespace n ON n.oid = parent.relnamespace "
                "WHERE n.nspname = current_schema() AND parent.relname = :table "
                "ORDER BY child.relname"
            ),
            {"table": table},
        )
    ).all()
    return [str(row[0]) for row in rows]


async def provision_partitions_async(
    session: Any,
    table: str,
    *,
    now: datetime | None = None,
    months_back: int = 1,
    months_ahead: int = 3,
) -> list[str]:
    if not await _async_is_partitioned(session, table):
        return []
    existing = set(await list_partitions_async(session, table))
    created: list[str] = []
    for month in month_bounds(now, months_back=months_back, months_ahead=months_ahead):
        name = partition_name(table, month)
        if name in existing:
            continue
        await session.execute(text(create_partition_sql(table, month)))
        created.append(name)
    return created


async def prune_partitions_async(
    session: Any,
    table: str,
    *,
    retention_months: int = 12,
    now: datetime | None = None,
) -> list[str]:
    if not await _async_is_partitioned(session, table):
        return []
    keep = max(1, int(retention_months))
    cutoff_month = add_months(month_start(now), -keep)
    dropped: list[str] = []
    for name in await list_partitions_async(session, table):
        month = _parse_partition_month(table, name)
        if month is None:
            continue
        if add_months(month, 1) <= cutoff_month:
            await session.execute(text(drop_partition_sql(name)))
            dropped.append(name)
    return dropped


# ---------------- Migration conversion helpers (synchronous Alembic connection) ----------------


def _schema_table_exists(conn: Connection, table: str) -> bool:
    return bool(
        conn.execute(
            text(
                "SELECT EXISTS ("
                "SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = current_schema() AND c.relname = :table "
                "AND c.relkind IN ('r', 'p')"
                ")"
            ),
            {"table": table},
        ).scalar()
    )


def _columns(conn: Connection, table: str) -> list[str]:
    rows = conn.execute(
        text(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = :table "
            "ORDER BY ordinal_position"
        ),
        {"table": table},
    ).all()
    return [str(row[0]) for row in rows]


def _constraint_defs(conn: Connection, table: str) -> list[tuple[str, str]]:
    rows = conn.execute(
        text(
            "SELECT c.conname, pg_get_constraintdef(c.oid) "
            "FROM pg_constraint c "
            "JOIN pg_class r ON r.oid = c.conrelid "
            "JOIN pg_namespace n ON n.oid = r.relnamespace "
            "WHERE n.nspname = current_schema() AND r.relname = :table "
            "AND c.contype IN ('c', 'f') "
            "ORDER BY c.conname"
        ),
        {"table": table},
    ).all()
    return [(str(row[0]), str(row[1])) for row in rows]


def _index_defs(conn: Connection, table: str, key: str) -> list[tuple[str, str, bool, bool, bool]]:
    rows = conn.execute(
        text(
            "SELECT i.relname, pg_get_indexdef(ix.indexrelid), ix.indisunique, ix.indisprimary, "
            "EXISTS ("
            "  SELECT 1 FROM unnest(ix.indkey) AS k "
            "  JOIN pg_attribute a ON a.attrelid = ix.indrelid AND a.attnum = k "
            "  WHERE a.attname = :key"
            ") AS has_key "
            "FROM pg_index ix "
            "JOIN pg_class i ON i.oid = ix.indexrelid "
            "JOIN pg_class t ON t.oid = ix.indrelid "
            "JOIN pg_namespace n ON n.oid = t.relnamespace "
            "WHERE n.nspname = current_schema() AND t.relname = :table "
            "ORDER BY i.relname"
        ),
        {"table": table, "key": key},
    ).all()
    return [(str(row[0]), str(row[1]), bool(row[2]), bool(row[3]), bool(row[4])) for row in rows]


def _inbound_foreign_keys(conn: Connection, table: str) -> list[tuple[str, str]]:
    rows = conn.execute(
        text(
            "SELECT src.relname, c.conname "
            "FROM pg_constraint c "
            "JOIN pg_class tgt ON tgt.oid = c.confrelid "
            "JOIN pg_class src ON src.oid = c.conrelid "
            "JOIN pg_namespace n ON n.oid = tgt.relnamespace "
            "WHERE c.contype = 'f' AND n.nspname = current_schema() AND tgt.relname = :table"
        ),
        {"table": table},
    ).all()
    return [(str(row[0]), str(row[1])) for row in rows]


def _sequence_name(conn: Connection, table: str) -> str | None:
    value = conn.execute(
        text("SELECT pg_get_serial_sequence(:table, 'id')"), {"table": table}
    ).scalar()
    return str(value) if value else None


def _copy_columns_sql(columns: Iterable[str]) -> str:
    quoted = ", ".join(f'"{validate_identifier(column)}"' for column in columns)
    return quoted


def _ensure_sequence_owned_by(conn: Connection, seq: str | None, table: str) -> None:
    if not seq:
        return
    conn.execute(text(f'ALTER SEQUENCE {seq} OWNED BY "{table}".id'))
    conn.execute(
        text(
            f"SELECT setval(CAST(:seq AS regclass), COALESCE(max(id), 1), "
            f'max(id) IS NOT NULL) FROM "{table}"'
        ),
        {"seq": seq},
    )


def _month_range_for_data(min_value: datetime | None, max_value: datetime | None) -> set[datetime]:
    months: set[datetime] = set()
    if min_value is None or max_value is None:
        return months
    current = month_start(min_value)
    last = month_start(max_value)
    while current <= last:
        months.add(current)
        current = add_months(current, 1)
    return months


def convert_table_to_partitioned(conn: Connection, table: str) -> bool:
    """Convert an existing regular table to monthly RANGE partitions in place."""
    validate_identifier(table)
    key = PARTITION_KEY_COLUMNS[table]
    validate_identifier(key)
    if not _schema_table_exists(conn, table) or table_is_partitioned(conn, table):
        return False

    columns = _columns(conn, table)
    checks_fks = _constraint_defs(conn, table)
    indexes = _index_defs(conn, table, key)
    inbound = _inbound_foreign_keys(conn, table)
    tmp = validate_identifier(f"{table}__partition_old")
    new = validate_identifier(f"{table}__partition_new")
    if _schema_table_exists(conn, tmp):
        conn.execute(text(f'DROP TABLE IF EXISTS "{tmp}" CASCADE'))
    if _schema_table_exists(conn, new):
        conn.execute(text(f'DROP TABLE IF EXISTS "{new}" CASCADE'))

    seq = _sequence_name(conn, table)
    data_bounds = conn.execute(text(f'SELECT min("{key}"), max("{key}") FROM "{table}"')).one()
    inbound_ddl = [(src, name) for src, name in inbound if src != table]
    for src, name in inbound_ddl:
        conn.execute(
            text(
                f'ALTER TABLE "{validate_identifier(src)}" DROP CONSTRAINT IF EXISTS "{validate_identifier(name)}"'
            )
        )

    conn.execute(text(f'ALTER TABLE "{table}" RENAME TO "{tmp}"'))
    if seq:
        conn.execute(text(f"ALTER SEQUENCE {seq} OWNED BY NONE"))
    conn.execute(
        text(
            f'CREATE TABLE "{new}" (LIKE "{tmp}" INCLUDING DEFAULTS INCLUDING STORAGE '
            f"INCLUDING COMMENTS) PARTITION BY RANGE ({key})"
        )
    )

    months = set(month_bounds(months_back=1, months_ahead=3))
    months |= _month_range_for_data(data_bounds[0], data_bounds[1])
    for month in sorted(months):
        child = validate_identifier(partition_name(table, month))
        start, end = partition_bounds(month)
        conn.execute(
            text(
                f'CREATE TABLE IF NOT EXISTS "{child}" PARTITION OF "{new}" '
                f"FOR VALUES FROM ('{start}') TO ('{end}')"
            )
        )

    quoted_columns = _copy_columns_sql(columns)
    conn.execute(
        text(f'INSERT INTO "{new}" ({quoted_columns}) SELECT {quoted_columns} FROM "{tmp}"')
    )
    conn.execute(text(f'DROP TABLE "{tmp}" CASCADE'))
    conn.execute(text(f'ALTER TABLE "{new}" RENAME TO "{table}"'))
    conn.execute(
        text(f'ALTER TABLE "{table}" ADD CONSTRAINT "{table}_pkey" PRIMARY KEY (id, {key})')
    )
    for name, definition in checks_fks:
        conn.execute(
            text(f'ALTER TABLE "{table}" ADD CONSTRAINT "{validate_identifier(name)}" {definition}')
        )
    for _index_name, index_def, unique, primary, has_key in indexes:
        if primary:
            continue
        statement = index_def
        if unique and not has_key:
            statement = statement.replace("CREATE UNIQUE INDEX", "CREATE INDEX", 1)
        conn.execute(text(statement))
    _ensure_sequence_owned_by(conn, seq, table)
    return True


def _restore_incident_foreign_keys(conn: Connection) -> None:
    if not _schema_table_exists(conn, "incidents"):
        return
    if _schema_table_exists(conn, "action_executions"):
        conn.execute(
            text(
                "DELETE FROM action_executions ae "
                "WHERE ae.incident_id IS NOT NULL "
                "AND NOT EXISTS (SELECT 1 FROM incidents i WHERE i.id = ae.incident_id)"
            )
        )
        has_fk = bool(
            conn.execute(
                text(
                    "SELECT EXISTS ("
                    "SELECT 1 FROM pg_constraint c JOIN pg_class t ON t.oid = c.conrelid "
                    "WHERE t.relname = 'action_executions' AND c.contype = 'f' "
                    "AND c.confrelid = 'incidents'::regclass"
                    ")"
                )
            ).scalar()
        )
        if not has_fk:
            conn.execute(
                text(
                    "ALTER TABLE action_executions ADD CONSTRAINT "
                    "action_executions_incident_id_fkey FOREIGN KEY (incident_id) "
                    "REFERENCES incidents(id) ON DELETE CASCADE"
                )
            )
    for child, action in (("strikes", "SET NULL"), ("tickets", "SET NULL")):
        if not _schema_table_exists(conn, child):
            continue
        conn.execute(
            text(
                f"UPDATE {child} c SET incident_id = NULL "
                "WHERE c.incident_id IS NOT NULL "
                "AND NOT EXISTS (SELECT 1 FROM incidents i WHERE i.id = c.incident_id)"
            )
        )
        has_fk = bool(
            conn.execute(
                text(
                    "SELECT EXISTS ("
                    "SELECT 1 FROM pg_constraint c JOIN pg_class t ON t.oid = c.conrelid "
                    f"WHERE t.relname = '{child}' AND c.contype = 'f' "
                    "AND c.confrelid = 'incidents'::regclass"
                    ")"
                )
            ).scalar()
        )
        if not has_fk:
            conn.execute(
                text(
                    f"ALTER TABLE {child} ADD CONSTRAINT {child}_incident_id_fkey "
                    f"FOREIGN KEY (incident_id) REFERENCES incidents(id) ON DELETE {action}"
                )
            )


def convert_table_to_regular(conn: Connection, table: str) -> bool:
    """Reverse ``convert_table_to_partitioned`` for migration downgrade."""
    validate_identifier(table)
    key = PARTITION_KEY_COLUMNS[table]
    validate_identifier(key)
    if not _schema_table_exists(conn, table) or not table_is_partitioned(conn, table):
        return False

    columns = _columns(conn, table)
    checks_fks = _constraint_defs(conn, table)
    indexes = _index_defs(conn, table, key)
    tmp = validate_identifier(f"{table}__partition_old")
    new = validate_identifier(f"{table}__partition_new")
    if _schema_table_exists(conn, tmp):
        conn.execute(text(f'DROP TABLE IF EXISTS "{tmp}" CASCADE'))
    if _schema_table_exists(conn, new):
        conn.execute(text(f'DROP TABLE IF EXISTS "{new}" CASCADE'))

    seq = _sequence_name(conn, table)
    conn.execute(text(f'ALTER TABLE "{table}" RENAME TO "{tmp}"'))
    if seq:
        conn.execute(text(f"ALTER SEQUENCE {seq} OWNED BY NONE"))
    conn.execute(
        text(
            f'CREATE TABLE "{new}" (LIKE "{tmp}" INCLUDING DEFAULTS INCLUDING STORAGE '
            f"INCLUDING COMMENTS)"
        )
    )
    quoted_columns = _copy_columns_sql(columns)
    conn.execute(
        text(f'INSERT INTO "{new}" ({quoted_columns}) SELECT {quoted_columns} FROM "{tmp}"')
    )
    conn.execute(text(f'DROP TABLE "{tmp}" CASCADE'))
    conn.execute(text(f'ALTER TABLE "{new}" RENAME TO "{table}"'))
    conn.execute(text(f'ALTER TABLE "{table}" ADD CONSTRAINT "{table}_pkey" PRIMARY KEY (id)'))
    for name, definition in checks_fks:
        conn.execute(
            text(f'ALTER TABLE "{table}" ADD CONSTRAINT "{validate_identifier(name)}" {definition}')
        )
    for index_name, index_def, unique, primary, _has_key in indexes:
        if primary:
            continue
        if table == "action_executions" and index_name == "ix_action_executions_idempotency_key":
            conn.execute(
                text(
                    "CREATE UNIQUE INDEX ix_action_executions_idempotency_key "
                    "ON action_executions (idempotency_key)"
                )
            )
            continue
        if table == "incidents" and index_name == "uq_incident_chat_message_revision":
            continue
        statement = index_def
        if unique:
            statement = statement.replace("CREATE INDEX", "CREATE UNIQUE INDEX", 1)
        conn.execute(text(statement))
    if table == "incidents":
        conn.execute(
            text(
                "ALTER TABLE incidents ADD CONSTRAINT uq_incident_chat_message_revision "
                "UNIQUE (chat_id, platform, message_id, message_revision)"
            )
        )
    _ensure_sequence_owned_by(conn, seq, table)
    if table == "incidents":
        _restore_incident_foreign_keys(conn)
    return True
