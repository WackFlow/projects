"""Онбординг организаций: очередь Telegram-уведомлений о заявках и решениях."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.engine import Connection, Inspector

revision: str = "0008_onboarding"
down_revision: str | None = "0007_stage8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _inspector(bind: Connection) -> Inspector:
    return sa.inspect(bind)


def _has_table(bind: Connection, table: str) -> bool:
    return bool(_inspector(bind).has_table(table))


def _has_index(bind: Connection, table: str, name: str) -> bool:
    if not _has_table(bind, table):
        return False
    return name in {
        item["name"] for item in _inspector(bind).get_indexes(table) if item.get("name") is not None
    }


def _create_index_if_missing(
    bind: Connection, table: str, name: str, columns: Sequence[str]
) -> None:
    if _has_table(bind, table) and not _has_index(bind, table, name):
        op.create_index(name, table, list(columns))


def _has_check(bind: Connection, table: str, name: str) -> bool:
    if not _has_table(bind, table):
        return False
    return name in {
        str(item.get("name"))
        for item in _inspector(bind).get_check_constraints(table)
        if item.get("name") is not None
    }


def _ensure_telegram_notifications(bind: Connection) -> None:
    if not _has_table(bind, "telegram_notifications"):
        op.create_table(
            "telegram_notifications",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("telegram_id", sa.BigInteger(), nullable=False),
            sa.Column(
                "user_id",
                sa.Integer(),
                sa.ForeignKey("users.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "org_id",
                sa.Integer(),
                sa.ForeignKey("organizations.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("kind", sa.String(length=40), nullable=False, server_default="org_pending"),
            sa.Column("text", sa.Text(), nullable=False, server_default=""),
            sa.Column(
                "buttons",
                sa.JSON(),
                nullable=False,
                server_default=sa.text("'[]'::json"),
            ),
            sa.Column("status", sa.String(length=20), nullable=False, server_default="pending"),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("error", sa.String(length=500), nullable=False, server_default=""),
            sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
    _create_index_if_missing(
        bind, "telegram_notifications", "ix_telegram_notifications_telegram_id", ["telegram_id"]
    )
    _create_index_if_missing(
        bind, "telegram_notifications", "ix_telegram_notifications_org_id", ["org_id"]
    )
    _create_index_if_missing(
        bind, "telegram_notifications", "ix_telegram_notifications_status", ["status"]
    )
    _create_index_if_missing(
        bind, "telegram_notifications", "ix_telegram_notifications_created_at", ["created_at"]
    )


def upgrade() -> None:
    bind = op.get_bind()
    _ensure_telegram_notifications(bind)
    if _has_table(bind, "organizations"):
        # Существующие статусы (approved/rejected/pending/demo) не меняем:
        # меняем только значение по умолчанию для новых организаций и добавляем CHECK.
        op.alter_column(
            "organizations",
            "status",
            server_default=sa.text("'pending'"),
            existing_type=sa.String(length=20),
            existing_nullable=False,
        )
        if not _has_check(bind, "organizations", "ck_organizations_status"):
            op.create_check_constraint(
                "ck_organizations_status",
                "organizations",
                "status IN ('pending', 'approved', 'rejected', 'demo')",
            )


def downgrade() -> None:
    bind = op.get_bind()
    if _has_table(bind, "organizations"):
        if _has_check(bind, "organizations", "ck_organizations_status"):
            op.drop_constraint("ck_organizations_status", "organizations", type_="check")
        op.alter_column(
            "organizations",
            "status",
            server_default=None,
            existing_type=sa.String(length=20),
            existing_nullable=False,
        )
    if _has_table(bind, "telegram_notifications"):
        op.drop_table("telegram_notifications")
