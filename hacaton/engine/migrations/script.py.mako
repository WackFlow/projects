"""Шаблон ревизии Alembic."""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa  # noqa: F401

revision: str = "0001_initial"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
