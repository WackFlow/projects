"""Персистентный outbox действий: статусы, lease, retry, идемпотентность, bucket-таблица."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.engine import Connection, Inspector

revision: str = "0010_action_outbox"
down_revision: str | None = "0009_ingress"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OUTBOX_COLUMNS: tuple[str, ...] = (
    "idempotency_key",
    "status",
    "attempts",
    "claim_generation",
    "max_attempts",
    "next_attempt_at",
    "claimed_at",
    "lease_until",
    "last_attempt_at",
    "completed_at",
    "dead_at",
    "diagnostics",
)
OUTBOX_INDEXES: tuple[tuple[str, Sequence[str], bool], ...] = (
    ("ix_action_executions_idempotency_key", ["idempotency_key"], True),
    ("ix_action_executions_status", ["status"], False),
    ("ix_action_executions_next_attempt_at", ["next_attempt_at"], False),
    (
        "ix_action_executions_platform_status_next",
        ["platform", "status", "next_attempt_at"],
        False,
    ),
    ("ix_action_executions_chat_status_id", ["chat_id", "status", "id"], False),
)


def _inspector(bind: Connection) -> Inspector:
    return sa.inspect(bind)


def _has_table(bind: Connection, table: str) -> bool:
    return bool(_inspector(bind).has_table(table))


def _has_column(bind: Connection, table: str, column: str) -> bool:
    if not _has_table(bind, table):
        return False
    return column in {item["name"] for item in _inspector(bind).get_columns(table)}


def _column_nullable(bind: Connection, table: str, column: str) -> bool | None:
    if not _has_table(bind, table):
        return None
    for item in _inspector(bind).get_columns(table):
        if item["name"] == column:
            return bool(item.get("nullable", True))
    return None


def _has_index(bind: Connection, table: str, name: str) -> bool:
    if not _has_table(bind, table):
        return False
    return name in {
        item["name"] for item in _inspector(bind).get_indexes(table) if item.get("name") is not None
    }


def _create_index_if_missing(
    bind: Connection,
    table: str,
    name: str,
    columns: Sequence[str],
    *,
    unique: bool = False,
) -> None:
    if _has_table(bind, table) and not _has_index(bind, table, name):
        op.create_index(name, table, list(columns), unique=unique)


def _has_check(bind: Connection, table: str, name: str) -> bool:
    if not _has_table(bind, table):
        return False
    return name in {
        str(item.get("name"))
        for item in _inspector(bind).get_check_constraints(table)
        if item.get("name") is not None
    }


def _ensure_action_rate_buckets(bind: Connection) -> None:
    if not _has_table(bind, "action_rate_buckets"):
        op.create_table(
            "action_rate_buckets",
            sa.Column("key", sa.String(length=80), primary_key=True),
            sa.Column("tokens", sa.Float(), nullable=False, server_default=sa.text("0")),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.text("now()"),
            ),
        )


def _ensure_action_execution_columns(bind: Connection) -> None:
    if not _has_table(bind, "action_executions"):
        return
    if not _has_column(bind, "action_executions", "idempotency_key"):
        op.add_column(
            "action_executions",
            sa.Column("idempotency_key", sa.String(length=80), nullable=True),
        )
    if not _has_column(bind, "action_executions", "status"):
        op.add_column(
            "action_executions",
            sa.Column(
                "status",
                sa.String(length=20),
                nullable=False,
                server_default=sa.text("'pending'"),
            ),
        )
    if not _has_column(bind, "action_executions", "attempts"):
        op.add_column(
            "action_executions",
            sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        )
    if not _has_column(bind, "action_executions", "claim_generation"):
        op.add_column(
            "action_executions",
            sa.Column(
                "claim_generation", sa.Integer(), nullable=False, server_default=sa.text("0")
            ),
        )
    if not _has_column(bind, "action_executions", "max_attempts"):
        op.add_column(
            "action_executions",
            sa.Column("max_attempts", sa.Integer(), nullable=False, server_default=sa.text("5")),
        )
    if not _has_column(bind, "action_executions", "next_attempt_at"):
        op.add_column(
            "action_executions",
            sa.Column(
                "next_attempt_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.text("now()"),
            ),
        )
    for nullable_column in (
        "claimed_at",
        "lease_until",
        "last_attempt_at",
        "completed_at",
        "dead_at",
    ):
        if not _has_column(bind, "action_executions", nullable_column):
            op.add_column(
                "action_executions",
                sa.Column(nullable_column, sa.DateTime(timezone=True), nullable=True),
            )
    if not _has_column(bind, "action_executions", "diagnostics"):
        op.add_column(
            "action_executions",
            sa.Column(
                "diagnostics",
                sa.JSON(),
                nullable=False,
                server_default=sa.text("'{}'::json"),
            ),
        )

    # Backfill legacy rows without overwriting already-migrated outbox state.
    bind.execute(
        sa.text(
            "UPDATE action_executions "
            "SET idempotency_key = 'legacy-' || id::text "
            "WHERE idempotency_key IS NULL"
        )
    )
    bind.execute(
        sa.text(
            "UPDATE action_executions "
            "SET status = CASE "
            "WHEN COALESCE((result ->> 'pending')::boolean, false) THEN 'pending' "
            "ELSE 'completed' END "
            "WHERE status IS NULL OR status = 'pending'"
        )
    )
    bind.execute(
        sa.text(
            "UPDATE action_executions "
            "SET next_attempt_at = COALESCE(created_at, now()) "
            "WHERE next_attempt_at IS NULL"
        )
    )
    bind.execute(
        sa.text(
            "UPDATE action_executions "
            "SET completed_at = COALESCE(created_at, now()) "
            "WHERE status = 'completed' AND completed_at IS NULL"
        )
    )
    if _column_nullable(bind, "action_executions", "idempotency_key"):
        op.alter_column(
            "action_executions",
            "idempotency_key",
            existing_type=sa.String(length=80),
            nullable=False,
        )
    if _has_table(bind, "action_executions") and not _has_check(
        bind, "action_executions", "ck_action_executions_status"
    ):
        op.create_check_constraint(
            "ck_action_executions_status",
            "action_executions",
            "status IN ('pending', 'in_progress', 'completed', 'dead')",
        )
    for name, columns, unique in OUTBOX_INDEXES:
        _create_index_if_missing(bind, "action_executions", name, columns, unique=unique)


def upgrade() -> None:
    bind = op.get_bind()
    _ensure_action_rate_buckets(bind)
    _ensure_action_execution_columns(bind)


def downgrade() -> None:
    bind = op.get_bind()
    if _has_table(bind, "action_rate_buckets"):
        op.drop_table("action_rate_buckets")
    if not _has_table(bind, "action_executions"):
        return
    for name, _columns, _unique in OUTBOX_INDEXES:
        if _has_index(bind, "action_executions", name):
            op.drop_index(name, table_name="action_executions")
    if _has_check(bind, "action_executions", "ck_action_executions_status"):
        op.drop_constraint("ck_action_executions_status", "action_executions", type_="check")
    for column in reversed(OUTBOX_COLUMNS):
        if _has_column(bind, "action_executions", column):
            op.drop_column("action_executions", column)
