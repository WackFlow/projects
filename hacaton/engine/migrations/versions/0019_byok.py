"""Keep self-service credentials independent of managed LLM settings."""

import sqlalchemy as sa
from alembic import op

revision = "0019_byok"
down_revision = "0018_panel_access"
branch_labels = None
depends_on = None


def upgrade() -> None:
    existing = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("organizations")}
    if "byok_key_enc" not in existing:
        op.add_column("organizations", sa.Column("byok_key_enc", sa.Text()))
    if "byok_provider" not in existing:
        op.add_column("organizations", sa.Column("byok_provider", sa.String(50)))
    for kind in ("text", "vision", "stt"):
        name = f"byok_{kind}_model"
        if name not in existing:
            op.add_column("organizations", sa.Column(name, sa.String(120)))


def downgrade() -> None:
    for column in ("stt_model", "vision_model", "text_model", "provider", "key_enc"):
        op.drop_column("organizations", f"byok_{column}")
