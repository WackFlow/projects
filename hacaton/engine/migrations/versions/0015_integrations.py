"""Phase 6: webhook schema/dual secrets/presets/archive and platform identities."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.engine import Connection

revision: str = "0015_integrations"
down_revision: str | None = "0014_product_governance"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLUMNS: tuple[tuple[str, sa.Column[sa.types.TypeEngine[object]]], ...] = (
    (
        "webhooks",
        sa.Column("secret_secondary_enc", sa.Text(), nullable=False, server_default=sa.text("''")),
    ),
    (
        "webhooks",
        sa.Column("schema_version", sa.String(10), nullable=False, server_default=sa.text("'1.0'")),
    ),
    (
        "webhooks",
        sa.Column("preset", sa.String(20), nullable=False, server_default=sa.text("'generic'")),
    ),
    (
        "webhook_deliveries",
        sa.Column(
            "payload_archive",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("'{}'::json"),
        ),
    ),
    ("webhook_deliveries", sa.Column("idempotency_key", sa.String(80), nullable=True)),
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
    if not _has_table(bind, "platform_identities"):
        op.create_table(
            "platform_identities",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "org_id",
                sa.Integer(),
                sa.ForeignKey("organizations.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("identity_key", sa.String(80), nullable=False),
            sa.Column("platform", sa.String(20), nullable=False),
            sa.Column("platform_user_id", sa.String(120), nullable=False),
            sa.Column("username", sa.String(120), nullable=True),
            sa.Column("created_by_user_id", sa.Integer(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
            sa.UniqueConstraint(
                "org_id", "platform", "platform_user_id", name="uq_platform_identity_account"
            ),
        )
        op.create_index("ix_platform_identities_org_id", "platform_identities", ["org_id"])
        op.create_index(
            "ix_platform_identities_identity_key", "platform_identities", ["identity_key"]
        )


def downgrade() -> None:
    bind = op.get_bind()
    if _has_table(bind, "platform_identities"):
        op.drop_table("platform_identities")
    for table, column in reversed(COLUMNS):
        if _has_column(bind, table, column.name):
            op.drop_column(table, column.name)
