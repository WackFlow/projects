"""Этап 5: активная организация пользователя (Telegram-авторизация и суперадмин)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.engine import Connection, Inspector

revision: str = "0004_stage5"
down_revision: str | None = "0003_stage4"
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


def _add_column_if_missing(bind: Connection, table: str, column: sa.Column[Any]) -> None:
    if _has_table(bind, table) and not _has_column(bind, table, column.name):
        op.add_column(table, column)


def upgrade() -> None:
    bind = op.get_bind()
    _add_column_if_missing(
        bind,
        "users",
        sa.Column(
            "active_org_id",
            sa.Integer(),
            sa.ForeignKey("organizations.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )


def downgrade() -> None:
    bind = op.get_bind()
    if _has_table(bind, "users") and _has_column(bind, "users", "active_org_id"):
        op.drop_column("users", "active_org_id")
