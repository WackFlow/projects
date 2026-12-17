"""Per-chat advanced moderation policy."""

import sqlalchemy as sa
from alembic import op

revision = "0020_advanced"
down_revision = "0019_byok"
branch_labels = None
depends_on = None


def _has_advanced() -> bool:
    return any(
        c["name"] == "advanced" for c in sa.inspect(op.get_bind()).get_columns("chat_settings")
    )


def upgrade() -> None:
    if not _has_advanced():
        op.add_column(
            "chat_settings",
            sa.Column("advanced", sa.JSON(), nullable=False, server_default=sa.text("'{}'::json")),
        )


def downgrade() -> None:
    if _has_advanced():
        op.drop_column("chat_settings", "advanced")
