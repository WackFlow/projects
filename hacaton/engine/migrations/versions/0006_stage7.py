"""Этап 7: VK-сообщество, callback-секреты, BYOK-аналитика и метрики."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.engine import Connection, Inspector

revision: str = "0006_stage7"
down_revision: str | None = "0005_stage6"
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


def _ensure_analytics_metrics(bind: Connection) -> None:
    if not _has_table(bind, "analytics_metrics"):
        op.create_table(
            "analytics_metrics",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "org_id",
                sa.Integer(),
                sa.ForeignKey("organizations.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("source", sa.String(length=30), nullable=False, server_default="manual"),
            sa.Column("day", sa.String(length=10), nullable=False),
            sa.Column("metrics", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint("org_id", "source", "day", name="uq_analytics_org_source_day"),
        )
    _create_index_if_missing(bind, "analytics_metrics", "ix_analytics_metrics_org_id", ["org_id"])
    _create_index_if_missing(bind, "analytics_metrics", "ix_analytics_metrics_day", ["day"])
    if _has_table(bind, "analytics_metrics") and not _has_unique(
        bind, "analytics_metrics", "uq_analytics_org_source_day"
    ):
        op.create_unique_constraint(
            "uq_analytics_org_source_day",
            "analytics_metrics",
            ["org_id", "source", "day"],
        )


def upgrade() -> None:
    bind = op.get_bind()
    _add_column_if_missing(
        bind,
        "organizations",
        sa.Column("vk_callback_secret_enc", sa.Text(), nullable=False, server_default=""),
    )
    _add_column_if_missing(
        bind,
        "organizations",
        sa.Column("vk_confirmation_code_enc", sa.Text(), nullable=False, server_default=""),
    )
    _add_column_if_missing(
        bind,
        "organizations",
        sa.Column("tgstat_api_key_enc", sa.Text(), nullable=False, server_default=""),
    )
    _add_column_if_missing(
        bind,
        "organizations",
        sa.Column(
            "analytics_settings",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("'{}'::json"),
        ),
    )
    _ensure_analytics_metrics(bind)


def downgrade() -> None:
    bind = op.get_bind()
    if _has_table(bind, "analytics_metrics"):
        op.drop_table("analytics_metrics")
    for column in (
        "analytics_settings",
        "tgstat_api_key_enc",
        "vk_confirmation_code_enc",
        "vk_callback_secret_enc",
    ):
        if _has_table(bind, "organizations") and _has_column(bind, "organizations", column):
            op.drop_column("organizations", column)
