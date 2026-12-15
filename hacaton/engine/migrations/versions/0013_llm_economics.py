"""Phase 4: LLM economics ledger, spend, routing metadata, appeals."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.engine import Connection

revision: str = "0013_llm_economics"
down_revision: str | None = "0012_security_phase3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

COLUMNS: tuple[tuple[str, sa.Column[sa.types.TypeEngine[object]]], ...] = (
    (
        "organizations",
        sa.Column(
            "llm_daily_usd_limit_micros", sa.Integer(), nullable=False, server_default=sa.text("0")
        ),
    ),
    ("organizations", sa.Column("llm_prompt_version", sa.String(80), nullable=True)),
    ("organizations", sa.Column("llm_strong_provider", sa.String(50), nullable=True)),
    ("organizations", sa.Column("llm_strong_base_url", sa.String(300), nullable=True)),
    ("organizations", sa.Column("llm_strong_model", sa.String(120), nullable=True)),
    ("organizations", sa.Column("llm_strong_api_key_enc", sa.Text(), nullable=True)),
    (
        "organizations",
        sa.Column(
            "llm_strong_input_cost_per_million_micros",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    ),
    (
        "organizations",
        sa.Column(
            "llm_strong_output_cost_per_million_micros",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    ),
    ("incidents", sa.Column("reason_code", sa.String(100), nullable=True)),
    ("incidents", sa.Column("simhash", sa.String(16), nullable=True)),
    ("incidents", sa.Column("cluster_id", sa.String(80), nullable=True)),
    ("incidents", sa.Column("llm_provider", sa.String(60), nullable=True)),
    ("incidents", sa.Column("llm_model", sa.String(120), nullable=True)),
    ("incidents", sa.Column("llm_tier", sa.String(20), nullable=True)),
    ("incidents", sa.Column("llm_prompt_version", sa.String(80), nullable=True)),
    (
        "incidents",
        sa.Column("llm_prompt_tokens", sa.Integer(), nullable=False, server_default=sa.text("0")),
    ),
    (
        "incidents",
        sa.Column(
            "llm_completion_tokens", sa.Integer(), nullable=False, server_default=sa.text("0")
        ),
    ),
    (
        "incidents",
        sa.Column("llm_cost_micros", sa.Integer(), nullable=False, server_default=sa.text("0")),
    ),
    (
        "incidents",
        sa.Column("meta_json", sa.JSON(), nullable=False, server_default=sa.text("'{}'::json")),
    ),
    (
        "chat_daily_stats",
        sa.Column("llm_deflected_calls", sa.Integer(), nullable=False, server_default=sa.text("0")),
    ),
    (
        "chat_daily_stats",
        sa.Column("clusters_total", sa.Integer(), nullable=False, server_default=sa.text("0")),
    ),
    (
        "llm_usage_daily",
        sa.Column("llm_deflected_calls", sa.Integer(), nullable=False, server_default=sa.text("0")),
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
    return name in {item["name"] for item in sa.inspect(bind).get_indexes(table)}


def upgrade() -> None:
    bind = op.get_bind()
    for table, column in COLUMNS:
        if not _has_column(bind, table, column.name):
            op.add_column(table, column.copy())
    if not _has_index(bind, "incidents", "ix_incidents_cluster_id"):
        op.create_index("ix_incidents_cluster_id", "incidents", ["cluster_id"])
    if not _has_table(bind, "llm_spend_daily"):
        op.create_table(
            "llm_spend_daily",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("scope_type", sa.String(20), nullable=False),
            sa.Column("scope_id", sa.Integer(), nullable=False, server_default=sa.text("0")),
            sa.Column("day", sa.String(10), nullable=False),
            sa.Column(
                "platform_cost_micros", sa.Integer(), nullable=False, server_default=sa.text("0")
            ),
            sa.Column(
                "byok_cost_micros", sa.Integer(), nullable=False, server_default=sa.text("0")
            ),
            sa.Column(
                "total_cost_micros", sa.Integer(), nullable=False, server_default=sa.text("0")
            ),
            sa.Column("prompt_tokens", sa.Integer(), nullable=False, server_default=sa.text("0")),
            sa.Column(
                "completion_tokens", sa.Integer(), nullable=False, server_default=sa.text("0")
            ),
            sa.Column("requests", sa.Integer(), nullable=False, server_default=sa.text("0")),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
            sa.UniqueConstraint("scope_type", "scope_id", "day", name="uq_llm_spend_scope_day"),
        )
        op.create_index("ix_llm_spend_daily_day", "llm_spend_daily", ["day"])
    if not _has_table(bind, "llm_request_ledger"):
        op.create_table(
            "llm_request_ledger",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("idempotency_key", sa.String(220), nullable=True),
            sa.Column(
                "org_id",
                sa.Integer(),
                sa.ForeignKey("organizations.id", ondelete="CASCADE"),
                nullable=True,
            ),
            sa.Column("chat_id", sa.Integer(), nullable=True),
            sa.Column("provider", sa.String(60), nullable=False, server_default=sa.text("''")),
            sa.Column("model", sa.String(120), nullable=False, server_default=sa.text("''")),
            sa.Column("tier", sa.String(20), nullable=False, server_default=sa.text("'fast'")),
            sa.Column(
                "prompt_version", sa.String(80), nullable=False, server_default=sa.text("''")
            ),
            sa.Column("status", sa.String(30), nullable=False, server_default=sa.text("'ok'")),
            sa.Column("prompt_tokens", sa.Integer(), nullable=False, server_default=sa.text("0")),
            sa.Column(
                "completion_tokens", sa.Integer(), nullable=False, server_default=sa.text("0")
            ),
            sa.Column("cost_micros", sa.Integer(), nullable=False, server_default=sa.text("0")),
            sa.Column("is_byok", sa.Boolean(), nullable=False, server_default=sa.text("false")),
            sa.Column("decision", sa.JSON(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
            sa.UniqueConstraint("idempotency_key", name="uq_llm_request_ledger_key"),
        )
        op.create_index("ix_llm_request_ledger_org_id", "llm_request_ledger", ["org_id"])
    if not _has_table(bind, "incident_appeals"):
        op.create_table(
            "incident_appeals",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "org_id",
                sa.Integer(),
                sa.ForeignKey("organizations.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("incident_id", sa.Integer(), nullable=False),
            sa.Column("kind", sa.String(20), nullable=False, server_default=sa.text("'appeal'")),
            sa.Column("label", sa.String(30), nullable=True),
            sa.Column("reason", sa.Text(), nullable=False, server_default=sa.text("''")),
            sa.Column("status", sa.String(20), nullable=False, server_default=sa.text("'open'")),
            sa.Column("sla_due_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_by_user_id", sa.Integer(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        )
        op.create_index("ix_incident_appeals_org_id", "incident_appeals", ["org_id"])
        op.create_index("ix_incident_appeals_incident_id", "incident_appeals", ["incident_id"])


def downgrade() -> None:
    bind = op.get_bind()
    for table in ("incident_appeals", "llm_request_ledger", "llm_spend_daily"):
        if _has_table(bind, table):
            op.drop_table(table)
    if _has_index(bind, "incidents", "ix_incidents_cluster_id"):
        op.drop_index("ix_incidents_cluster_id", table_name="incidents")
    for table, column in reversed(COLUMNS):
        if _has_column(bind, table, column.name):
            op.drop_column(table, column.name)
