"""One active email challenge per account and purpose."""

import sqlalchemy as sa
from alembic import op

revision = "0017_auth_otp"
down_revision = "0016_chat_ranks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table("auth_otp"):
        return
    op.create_table(
        "auth_otp",
        sa.Column(
            "user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("purpose", sa.String(16), primary_key=True),
        sa.Column("digest", sa.String(128)),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempts", sa.Integer, nullable=False),
    )


def downgrade() -> None:
    op.drop_table("auth_otp")
