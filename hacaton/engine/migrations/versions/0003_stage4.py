"""Этап 4: журнал исполнения действий (вердикт, попытка, результат)."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.engine import Connection, Inspector

revision: str = "0003_stage4"
down_revision: str | None = "0002_stage3"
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


def _ensure_action_executions(bind: Connection) -> None:
    if not _has_table(bind, "action_executions"):
        op.create_table(
            "action_executions",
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
            sa.Column(
                "incident_id",
                sa.Integer(),
                sa.ForeignKey("incidents.id", ondelete="CASCADE"),
                nullable=True,
            ),
            sa.Column("platform", sa.String(length=30), nullable=False),
            sa.Column("external_chat_id", sa.String(length=120), nullable=False),
            sa.Column("message_id", sa.String(length=120), nullable=True),
            sa.Column("action_type", sa.String(length=40), nullable=False),
            sa.Column("verdict", sa.JSON(), nullable=False),
            sa.Column("attempt", sa.JSON(), nullable=False),
            sa.Column("result", sa.JSON(), nullable=False),
            sa.Column("ok", sa.Boolean(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
    _create_index_if_missing(bind, "action_executions", "ix_action_executions_org_id", ["org_id"])
    _create_index_if_missing(bind, "action_executions", "ix_action_executions_chat_id", ["chat_id"])
    _create_index_if_missing(
        bind, "action_executions", "ix_action_executions_incident_id", ["incident_id"]
    )
    _create_index_if_missing(
        bind, "action_executions", "ix_action_executions_created_at", ["created_at"]
    )


def upgrade() -> None:
    bind = op.get_bind()
    _ensure_action_executions(bind)


def downgrade() -> None:
    bind = op.get_bind()
    if _has_table(bind, "action_executions"):
        op.drop_table("action_executions")
