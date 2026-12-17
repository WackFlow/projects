"""Count only independently accepted messages towards chat trust."""

import sqlalchemy as sa
from alembic import op

revision = "0023_trust"
down_revision = "0022_protection"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = sa.inspect(op.get_bind()).get_columns("user_activity")
    if not any(column["name"] == "clean_messages" for column in columns):
        op.add_column(
            "user_activity",
            sa.Column("clean_messages", sa.Integer(), nullable=False, server_default="0"),
        )


def downgrade() -> None:
    op.drop_column("user_activity", "clean_messages")
