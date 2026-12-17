"""Encrypted organization VirusTotal key and expiring public hash verdicts."""

import sqlalchemy as sa
from alembic import op

revision = "0021_antivirus"
down_revision = "0020_advanced"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "virustotal_api_key_enc" not in {c["name"] for c in inspector.get_columns("organizations")}:
        op.add_column("organizations", sa.Column("virustotal_api_key_enc", sa.Text()))
    if not inspector.has_table("antivirus_verdicts"):
        op.create_table(
            "antivirus_verdicts",
            sa.Column("provider", sa.String(20), primary_key=True),
            sa.Column("digest", sa.String(64), primary_key=True),
            sa.Column("malicious", sa.Boolean(), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False, index=True),
        )


def downgrade() -> None:
    op.drop_table("antivirus_verdicts")
    op.drop_column("organizations", "virustotal_api_key_enc")
