"""Phase 3: security and privacy schema (sessions metadata, 2FA, API key limits)."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.engine import Connection

revision: str = "0012_security_phase3"
down_revision: str | None = "0011_db_scale"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLUMNS: tuple[tuple[str, sa.Column[sa.types.TypeEngine[object]]], ...] = (
    ("users", sa.Column("totp_secret_enc", sa.Text(), nullable=True)),
    (
        "users",
        sa.Column("totp_enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    ),
    ("users", sa.Column("totp_last_used_at", sa.DateTime(timezone=True), nullable=True)),
    ("auth_sessions", sa.Column("ip_address", sa.String(64), nullable=True)),
    ("auth_sessions", sa.Column("user_agent", sa.String(500), nullable=True)),
    ("auth_sessions", sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True)),
    ("auth_sessions", sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True)),
    ("api_keys", sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True)),
    ("api_keys", sa.Column("per_minute_limit", sa.Integer(), nullable=True)),
    ("api_keys", sa.Column("rotated_from_id", sa.Integer(), nullable=True)),
)


def _has_column(bind: Connection, table: str, column: str) -> bool:
    inspector = sa.inspect(bind)
    if not inspector.has_table(table):
        return False
    return column in {item["name"] for item in inspector.get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    for table, column in COLUMNS:
        if not _has_column(bind, table, column.name):
            op.add_column(table, column.copy())


def downgrade() -> None:
    bind = op.get_bind()
    for table, column in reversed(COLUMNS):
        if _has_column(bind, table, column.name):
            op.drop_column(table, column.name)
