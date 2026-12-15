"""Phase 2: monthly partitions, scale indexes, org quotas.

PostgreSQL native RANGE partitioning is applied to incidents, action_executions,
audit_log, webhook_deliveries and audience_events.  The ORM keeps mapping ``id``
as its identity column; PostgreSQL stores composite primary keys including the
partition key.  Existing data is copied into monthly partitions in the same
transaction; downgrade merges everything back into regular tables.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.engine import Connection

from app.services.db_partitions import (
    PARTITIONED_TABLES,
    convert_table_to_partitioned,
    convert_table_to_regular,
)

revision: str = "0011_db_scale"
down_revision: str | None = "0010_action_outbox"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ORG_QUOTA_COLUMNS: tuple[tuple[str, int], ...] = (
    ("max_chats", 100),
    ("max_events_per_minute", 600),
    ("max_webhooks", 20),
)
SCALE_INDEXES: tuple[tuple[str, str], ...] = (
    (
        "ix_incidents_org_created_id",
        "CREATE INDEX IF NOT EXISTS ix_incidents_org_created_id "
        "ON incidents (org_id, created_at, id)",
    ),
    (
        "ix_incidents_org_verdict_partial",
        "CREATE INDEX IF NOT EXISTS ix_incidents_org_verdict_partial "
        "ON incidents (org_id, created_at) WHERE verdict = 'block'",
    ),
    (
        "ix_incidents_created_at_brin",
        "CREATE INDEX IF NOT EXISTS ix_incidents_created_at_brin "
        "ON incidents USING brin (created_at)",
    ),
    (
        "ix_action_executions_org_created_id",
        "CREATE INDEX IF NOT EXISTS ix_action_executions_org_created_id "
        "ON action_executions (org_id, created_at, id)",
    ),
    (
        "ix_action_executions_pending_next",
        "CREATE INDEX IF NOT EXISTS ix_action_executions_pending_next "
        "ON action_executions (platform, next_attempt_at, id) WHERE status = 'pending'",
    ),
    (
        "ix_action_executions_dead_org",
        "CREATE INDEX IF NOT EXISTS ix_action_executions_dead_org "
        "ON action_executions (org_id, dead_at) WHERE status = 'dead'",
    ),
    (
        "ix_action_executions_created_at_brin",
        "CREATE INDEX IF NOT EXISTS ix_action_executions_created_at_brin "
        "ON action_executions USING brin (created_at)",
    ),
    (
        "ix_audit_log_org_id_id",
        "CREATE INDEX IF NOT EXISTS ix_audit_log_org_id_id ON audit_log (org_id, id)",
    ),
    (
        "ix_audit_log_created_at_brin",
        "CREATE INDEX IF NOT EXISTS ix_audit_log_created_at_brin "
        "ON audit_log USING brin (created_at)",
    ),
    (
        "ix_webhook_deliveries_org_id_id",
        "CREATE INDEX IF NOT EXISTS ix_webhook_deliveries_org_id_id "
        "ON webhook_deliveries (org_id, id)",
    ),
    (
        "ix_webhook_deliveries_pending_next",
        "CREATE INDEX IF NOT EXISTS ix_webhook_deliveries_pending_next "
        "ON webhook_deliveries (next_attempt_at, id) WHERE status = 'pending'",
    ),
    (
        "ix_webhook_deliveries_created_at_brin",
        "CREATE INDEX IF NOT EXISTS ix_webhook_deliveries_created_at_brin "
        "ON webhook_deliveries USING brin (created_at)",
    ),
    (
        "ix_audience_events_org_joined_id",
        "CREATE INDEX IF NOT EXISTS ix_audience_events_org_joined_id "
        "ON audience_events (org_id, joined_at, id)",
    ),
    (
        "ix_audience_events_created_at_brin",
        "CREATE INDEX IF NOT EXISTS ix_audience_events_created_at_brin "
        "ON audience_events USING brin (created_at)",
    ),
    (
        "ix_chats_org_id_id",
        "CREATE INDEX IF NOT EXISTS ix_chats_org_id_id ON chats (org_id, id)",
    ),
    (
        "ix_chats_org_status",
        "CREATE INDEX IF NOT EXISTS ix_chats_org_status ON chats (org_id, status)",
    ),
)


def _has_table(bind: Connection, table: str) -> bool:
    return bool(sa.inspect(bind).has_table(table))


def _has_column(bind: Connection, table: str, column: str) -> bool:
    if not _has_table(bind, table):
        return False
    return column in {item["name"] for item in sa.inspect(bind).get_columns(table)}


def _has_index(bind: Connection, table: str, name: str) -> bool:
    if not _has_table(bind, table):
        return False
    return name in {
        item["name"] for item in sa.inspect(bind).get_indexes(table) if item.get("name") is not None
    }


def _is_postgresql(bind: Connection) -> bool:
    return bind.dialect.name == "postgresql"


def upgrade() -> None:
    bind = op.get_bind()
    if not _is_postgresql(bind):
        return
    for column, default in ORG_QUOTA_COLUMNS:
        if _has_table(bind, "organizations") and not _has_column(bind, "organizations", column):
            op.add_column(
                "organizations",
                sa.Column(
                    column, sa.Integer(), nullable=False, server_default=sa.text(str(default))
                ),
            )
    for table in PARTITIONED_TABLES:
        convert_table_to_partitioned(bind, table)
    for _name, statement in SCALE_INDEXES:
        bind.execute(sa.text(statement))


def downgrade() -> None:
    bind = op.get_bind()
    if not _is_postgresql(bind):
        return
    for name, _statement in reversed(SCALE_INDEXES):
        table = name.split("_")[1] if name.startswith("ix_") else ""
        _ = table
        bind.execute(sa.text(f"DROP INDEX IF EXISTS {name}"))
    for table in reversed(PARTITIONED_TABLES):
        convert_table_to_regular(bind, table)
    for column, _default in ORG_QUOTA_COLUMNS:
        if _has_column(bind, "organizations", column):
            op.drop_column("organizations", column)
