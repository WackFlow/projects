"""Per-chat delegated moderation ranks."""

import sqlalchemy as sa
from alembic import op

revision = "0016_chat_ranks"
down_revision = "0015_integrations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 0001 creates the current metadata on fresh installations.
    if sa.inspect(op.get_bind()).has_table("chat_ranks"):
        return
    op.create_table(
        "chat_ranks",
        sa.Column(
            "chat_id", sa.Integer(), sa.ForeignKey("chats.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("platform_user_id", sa.String(120), primary_key=True),
        sa.Column("rank", sa.String(20), nullable=False),
        sa.CheckConstraint("rank IN ('helper', 'moderator', 'senior')", name="ck_chat_ranks_rank"),
    )


def downgrade() -> None:
    op.drop_table("chat_ranks")
