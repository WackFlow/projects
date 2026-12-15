"""Этап 8: сетки чатов (networks) и HMAC-вебхуки с журналом доставок."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.engine import Connection, Inspector

revision: str = "0007_stage8"
down_revision: str | None = "0006_stage7"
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


def _add_column_if_missing(bind: Connection, table: str, column: sa.Column[Any]) -> None:
    if _has_table(bind, table) and not _has_column(bind, table, column.name):
        op.add_column(table, column)


def _create_index_if_missing(
    bind: Connection, table: str, name: str, columns: Sequence[str]
) -> None:
    if _has_table(bind, table) and not _has_index(bind, table, name):
        op.create_index(name, table, list(columns))


def _ensure_webhook_deliveries(bind: Connection) -> None:
    if not _has_table(bind, "webhook_deliveries"):
        op.create_table(
            "webhook_deliveries",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "webhook_id",
                sa.Integer(),
                sa.ForeignKey("webhooks.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "org_id",
                sa.Integer(),
                sa.ForeignKey("organizations.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("event", sa.String(length=40), nullable=False, server_default="incident"),
            sa.Column("target_host", sa.String(length=255), nullable=False, server_default=""),
            sa.Column("status", sa.String(length=20), nullable=False, server_default="pending"),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
            sa.Column("http_status", sa.Integer(), nullable=True),
            sa.Column("error", sa.String(length=300), nullable=False, server_default=""),
            sa.Column(
                "payload",
                sa.JSON(),
                nullable=False,
                server_default=sa.text("'{}'::json"),
            ),
            sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        )
    _create_index_if_missing(
        bind, "webhook_deliveries", "ix_webhook_deliveries_webhook_id", ["webhook_id"]
    )
    _create_index_if_missing(bind, "webhook_deliveries", "ix_webhook_deliveries_org_id", ["org_id"])
    _create_index_if_missing(bind, "webhook_deliveries", "ix_webhook_deliveries_status", ["status"])
    _create_index_if_missing(
        bind, "webhook_deliveries", "ix_webhook_deliveries_expires_at", ["expires_at"]
    )


def _migrate_plain_webhook_secrets(bind: Connection) -> None:
    if not _has_table(bind, "webhooks") or not _has_column(bind, "webhooks", "secret"):
        return
    if _has_column(bind, "webhooks", "secret_enc"):
        from app.core.security import encrypt_secret

        rows = bind.execute(
            sa.text("SELECT id, secret FROM webhooks WHERE secret IS NOT NULL AND secret <> ''")
        ).fetchall()
        for row in rows:
            encrypted = encrypt_secret(str(row[1]))
            bind.execute(
                sa.text("UPDATE webhooks SET secret_enc = :enc WHERE id = :row_id"),
                {"enc": encrypted, "row_id": row[0]},
            )
    op.drop_column("webhooks", "secret")


def upgrade() -> None:
    bind = op.get_bind()
    _add_column_if_missing(
        bind,
        "networks",
        sa.Column("description", sa.String(length=500), nullable=False, server_default=""),
    )
    _add_column_if_missing(
        bind,
        "webhooks",
        sa.Column("name", sa.String(length=200), nullable=False, server_default=""),
    )
    _add_column_if_missing(
        bind,
        "webhooks",
        sa.Column(
            "network_id",
            sa.Integer(),
            sa.ForeignKey("networks.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    _create_index_if_missing(bind, "webhooks", "ix_webhooks_network_id", ["network_id"])
    _add_column_if_missing(
        bind,
        "webhooks",
        sa.Column("secret_enc", sa.Text(), nullable=False, server_default=""),
    )
    _ensure_webhook_deliveries(bind)
    _migrate_plain_webhook_secrets(bind)


def downgrade() -> None:
    bind = op.get_bind()
    if _has_table(bind, "webhook_deliveries"):
        op.drop_table("webhook_deliveries")
    if _has_table(bind, "webhooks"):
        if _has_index(bind, "webhooks", "ix_webhooks_network_id"):
            op.drop_index("ix_webhooks_network_id", table_name="webhooks")
        for column in ("secret_enc", "network_id", "name"):
            if _has_column(bind, "webhooks", column):
                op.drop_column("webhooks", column)
        if not _has_column(bind, "webhooks", "secret"):
            op.add_column(
                "webhooks",
                sa.Column("secret", sa.String(length=120), nullable=False, server_default=""),
            )
    if _has_table(bind, "networks") and _has_column(bind, "networks", "description"):
        op.drop_column("networks", "description")
