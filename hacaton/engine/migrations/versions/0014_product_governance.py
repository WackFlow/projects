"""Phase 5: product governance schema (plans, shadow mode, invitations, digests)."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.engine import Connection

revision: str = "0014_product_governance"
down_revision: str | None = "0013_llm_economics"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLUMNS: tuple[tuple[str, sa.Column[sa.types.TypeEngine[object]]], ...] = (
    (
        "organizations",
        sa.Column("plan", sa.String(20), nullable=False, server_default=sa.text("'trial'")),
    ),
    ("organizations", sa.Column("trial_ends_at", sa.DateTime(timezone=True), nullable=True)),
    ("organizations", sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True)),
    ("organizations", sa.Column("verified_domain", sa.String(200), nullable=True)),
    (
        "organizations",
        sa.Column("shadow_mode", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    ),
    (
        "organizations",
        sa.Column(
            "max_messages_per_day", sa.Integer(), nullable=False, server_default=sa.text("0")
        ),
    ),
    (
        "organizations",
        sa.Column("digest_enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    ),
    ("organizations", sa.Column("digest_last_sent_at", sa.DateTime(timezone=True), nullable=True)),
    ("users", sa.Column("email_verified_at", sa.DateTime(timezone=True), nullable=True)),
    (
        "chats",
        sa.Column("shadow_mode", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    ),
    (
        "chats",
        sa.Column(
            "bot_permissions", sa.JSON(), nullable=False, server_default=sa.text("'{}'::json")
        ),
    ),
    (
        "incidents",
        sa.Column("dry_run", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    ),
)


def _has_table(bind: Connection, table: str) -> bool:
    return bool(sa.inspect(bind).has_table(table))


def _has_column(bind: Connection, table: str, column: str) -> bool:
    if not _has_table(bind, table):
        return False
    return column in {item["name"] for item in sa.inspect(bind).get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    for table, column in COLUMNS:
        if not _has_column(bind, table, column.name):
            op.add_column(table, column.copy())
    if not _has_table(bind, "invitations"):
        op.create_table(
            "invitations",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("kind", sa.String(30), nullable=False, server_default=sa.text("'member'")),
            sa.Column(
                "org_id",
                sa.Integer(),
                sa.ForeignKey("organizations.id", ondelete="CASCADE"),
                nullable=True,
            ),
            sa.Column("email", sa.String(320), nullable=True),
            sa.Column("role", sa.String(20), nullable=False, server_default=sa.text("'viewer'")),
            sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
            sa.Column("token_prefix", sa.String(16), nullable=False, server_default=sa.text("''")),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("accepted_by_user_id", sa.Integer(), nullable=True),
            sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_by_user_id", sa.Integer(), nullable=True),
            sa.Column("note", sa.String(300), nullable=False, server_default=sa.text("''")),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        )
        op.create_index("ix_invitations_org_id", "invitations", ["org_id"])
        op.create_index("ix_invitations_token_hash", "invitations", ["token_hash"], unique=True)
    if not _has_table(bind, "digest_runs"):
        op.create_table(
            "digest_runs",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "org_id",
                sa.Integer(),
                sa.ForeignKey("organizations.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("period_start", sa.DateTime(timezone=True), nullable=False),
            sa.Column("period_end", sa.DateTime(timezone=True), nullable=False),
            sa.Column("payload", sa.JSON(), nullable=False, server_default=sa.text("'{}'::json")),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        )
        op.create_index("ix_digest_runs_org_id", "digest_runs", ["org_id"])


def downgrade() -> None:
    bind = op.get_bind()
    for table in ("digest_runs", "invitations"):
        if _has_table(bind, table):
            op.drop_table(table)
    for table, column in reversed(COLUMNS):
        if _has_column(bind, table, column.name):
            op.drop_column(table, column.name)
