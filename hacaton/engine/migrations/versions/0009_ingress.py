"""Transactional ingress receipts; the expiry index also serves the retention worker."""

import sqlalchemy as sa
from alembic import op

revision = "0009_ingress"
down_revision = "0008_onboarding"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 0001 uses live metadata for a fresh installation.
    if not sa.inspect(op.get_bind()).has_table("ingress_receipts"):
        op.create_table(
            "ingress_receipts",
            sa.Column("key", sa.String(64), primary_key=True),
            sa.Column(
                "chat_id", sa.Integer, sa.ForeignKey("chats.id", ondelete="CASCADE"), nullable=False
            ),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("result", sa.JSON, nullable=False),
        )
        op.create_index("ix_ingress_receipts_expires_at", "ingress_receipts", ["expires_at"])


def downgrade() -> None:
    op.drop_table("ingress_receipts")
