"""Этап 3: версии политик, ревизии инцидентов, лимиты и метрики LLM."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.engine import Connection, Inspector

revision: str = "0002_stage3"
down_revision: str | None = "0001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _inspector(bind: Connection) -> Inspector:
    return sa.inspect(bind)


def _has_table(bind: Connection, table: str) -> bool:
    return bool(_inspector(bind).has_table(table))


def _has_column(bind: Connection, table: str, column: str) -> bool:
    if not _has_table(bind, table):
        return False
    return column in {item["name"] for item in _inspector(bind).get_columns(table)}


def _has_index(bind: Connection, table: str, name: str) -> bool:
    if not _has_table(bind, table):
        return False
    return name in {
        item["name"] for item in _inspector(bind).get_indexes(table) if item.get("name") is not None
    }


def _has_unique(bind: Connection, table: str, name: str) -> bool:
    if not _has_table(bind, table):
        return False
    return name in {
        item["name"]
        for item in _inspector(bind).get_unique_constraints(table)
        if item.get("name") is not None
    }


def _add_column_if_missing(bind: Connection, table: str, column: sa.Column[Any]) -> None:
    if _has_table(bind, table) and not _has_column(bind, table, column.name):
        op.add_column(table, column)


def _create_index_if_missing(
    bind: Connection, table: str, name: str, columns: Sequence[str]
) -> None:
    if _has_table(bind, table) and not _has_index(bind, table, name):
        op.create_index(name, table, list(columns))


def _create_unique_if_missing(
    bind: Connection, table: str, name: str, columns: Sequence[str]
) -> None:
    if _has_table(bind, table) and not _has_unique(bind, table, name):
        op.create_unique_constraint(name, table, list(columns))


def _drop_table_if_exists(bind: Connection, table: str) -> None:
    if _has_table(bind, table):
        op.drop_table(table)


def _drop_index_if_exists(bind: Connection, table: str, name: str) -> None:
    if _has_table(bind, table) and _has_index(bind, table, name):
        op.drop_index(name, table_name=table)


def _drop_unique_if_exists(bind: Connection, table: str, name: str) -> None:
    if _has_table(bind, table) and _has_unique(bind, table, name):
        op.drop_constraint(name, table, type_="unique")


def _drop_columns_if_exist(bind: Connection, table: str, columns: Sequence[str]) -> None:
    if not _has_table(bind, table):
        return
    existing = {item["name"] for item in _inspector(bind).get_columns(table)}
    for column in columns:
        if column in existing:
            op.drop_column(table, column)


def _int_zero_column(name: str) -> sa.Column[Any]:
    return sa.Column(name, sa.Integer(), nullable=False, server_default=sa.text("0"))


def _ensure_policy_versions(bind: Connection) -> None:
    if not _has_table(bind, "policy_versions"):
        op.create_table(
            "policy_versions",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "org_id",
                sa.Integer(),
                sa.ForeignKey("organizations.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "chat_id",
                sa.Integer(),
                sa.ForeignKey("chats.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("version", sa.Integer(), nullable=False),
            sa.Column("config", sa.JSON(), nullable=False),
            sa.Column(
                "created_by_user_id",
                sa.Integer(),
                sa.ForeignKey("users.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint("chat_id", "version", name="uq_policy_chat_version"),
        )
    _create_index_if_missing(bind, "policy_versions", "ix_policy_versions_org_id", ["org_id"])
    _create_index_if_missing(bind, "policy_versions", "ix_policy_versions_chat_id", ["chat_id"])


def _ensure_llm_usage_daily(bind: Connection) -> None:
    if not _has_table(bind, "llm_usage_daily"):
        op.create_table(
            "llm_usage_daily",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "org_id",
                sa.Integer(),
                sa.ForeignKey("organizations.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("day", sa.String(length=10), nullable=False),
            _int_zero_column("llm_calls"),
            _int_zero_column("llm_cached_calls"),
            _int_zero_column("llm_skipped_calls"),
            _int_zero_column("llm_limit_skips"),
            _int_zero_column("llm_failed_calls"),
            _int_zero_column("llm_prompt_tokens"),
            _int_zero_column("llm_completion_tokens"),
            _int_zero_column("llm_cost_micros"),
            _int_zero_column("tokens_saved"),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint("org_id", "day", name="uq_llm_usage_org_day"),
        )
    _create_index_if_missing(bind, "llm_usage_daily", "ix_llm_usage_daily_org_id", ["org_id"])


def upgrade() -> None:
    bind = op.get_bind()

    _add_column_if_missing(
        bind,
        "organizations",
        sa.Column("is_demo", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    _add_column_if_missing(
        bind,
        "organizations",
        sa.Column(
            "incident_retention_days",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("30"),
        ),
    )
    _add_column_if_missing(
        bind,
        "organizations",
        sa.Column(
            "llm_daily_token_limit",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    _add_column_if_missing(
        bind,
        "organizations",
        sa.Column("llm_max_tokens", sa.Integer(), nullable=True),
    )
    _add_column_if_missing(
        bind,
        "organizations",
        sa.Column("llm_timeout_seconds", sa.Float(), nullable=True),
    )

    _add_column_if_missing(
        bind,
        "chats",
        sa.Column("policy_version", sa.Integer(), nullable=False, server_default=sa.text("1")),
    )

    _ensure_policy_versions(bind)

    _add_column_if_missing(
        bind,
        "incidents",
        sa.Column("message_revision", sa.String(length=64), nullable=True),
    )
    _add_column_if_missing(
        bind,
        "incidents",
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    _create_index_if_missing(
        bind, "incidents", "ix_incidents_message_revision", ["message_revision"]
    )
    _create_index_if_missing(bind, "incidents", "ix_incidents_expires_at", ["expires_at"])
    _create_unique_if_missing(
        bind,
        "incidents",
        "uq_incident_chat_message_revision",
        ["chat_id", "platform", "message_id", "message_revision"],
    )

    for column_name in (
        "llm_cached_calls",
        "llm_skipped_calls",
        "llm_limit_skips",
        "llm_failed_calls",
        "llm_prompt_tokens",
        "llm_completion_tokens",
        "llm_cost_micros",
    ):
        _add_column_if_missing(bind, "chat_daily_stats", _int_zero_column(column_name))

    _ensure_llm_usage_daily(bind)


def downgrade() -> None:
    bind = op.get_bind()

    _drop_table_if_exists(bind, "llm_usage_daily")

    _drop_columns_if_exist(
        bind,
        "chat_daily_stats",
        [
            "llm_cached_calls",
            "llm_skipped_calls",
            "llm_limit_skips",
            "llm_failed_calls",
            "llm_prompt_tokens",
            "llm_completion_tokens",
            "llm_cost_micros",
        ],
    )

    _drop_unique_if_exists(bind, "incidents", "uq_incident_chat_message_revision")
    _drop_index_if_exists(bind, "incidents", "ix_incidents_expires_at")
    _drop_index_if_exists(bind, "incidents", "ix_incidents_message_revision")
    _drop_columns_if_exist(bind, "incidents", ["expires_at", "message_revision"])

    _drop_table_if_exists(bind, "policy_versions")
    _drop_columns_if_exist(bind, "chats", ["policy_version"])
    _drop_columns_if_exist(
        bind,
        "organizations",
        [
            "llm_timeout_seconds",
            "llm_max_tokens",
            "llm_daily_token_limit",
            "incident_retention_days",
            "is_demo",
        ],
    )
