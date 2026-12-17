"""Preserve Telegram group defaults across scheduled locks and restarts."""

import sqlalchemy as sa
from alembic import op

revision = "0022_protection"
down_revision = "0021_antivirus"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = sa.inspect(op.get_bind()).get_columns("chat_settings")
    if not any(c["name"] == "night_snapshot" for c in columns):
        op.add_column(
            "chat_settings",
            sa.Column(
                "night_snapshot", sa.JSON(), nullable=False, server_default=sa.text("'{}'::json")
            ),
        )


def downgrade() -> None:
    op.drop_column("chat_settings", "night_snapshot")
