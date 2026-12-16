"""Owner opt-in for Telegram chat ranks. Existing ranks stay bot-only."""

import sqlalchemy as sa
from alembic import op

revision = "0018_panel_access"
down_revision = "0017_auth_otp"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 0001 uses current metadata on a fresh install.
    if any(
        c["name"] == "panel_owner_id" for c in sa.inspect(op.get_bind()).get_columns("chat_ranks")
    ):
        return
    op.add_column(
        "chat_ranks",
        sa.Column("panel_owner_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL")),
    )
    op.add_column("chat_ranks", sa.Column("panel_rank", sa.String(20)))
    op.create_index("ix_chat_ranks_panel", "chat_ranks", ["platform_user_id", "panel_owner_id"])
    op.drop_constraint("ck_chat_ranks_rank", "chat_ranks", type_="check")
    op.create_check_constraint(
        "ck_chat_ranks_rank",
        "chat_ranks",
        "rank IN ('helper','moderator','senior','admin','director')",
    )


def downgrade() -> None:
    op.drop_index("ix_chat_ranks_panel", table_name="chat_ranks")
    op.drop_column("chat_ranks", "panel_rank")
    op.drop_column("chat_ranks", "panel_owner_id")
    op.drop_constraint("ck_chat_ranks_rank", "chat_ranks", type_="check")
    op.execute("UPDATE chat_ranks SET rank='senior' WHERE rank IN ('admin','director')")
    op.create_check_constraint(
        "ck_chat_ranks_rank", "chat_ranks", "rank IN ('helper','moderator','senior')"
    )
