"""Этап 6: face control, заявки на вход, аудитория, контент-фильтры."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.engine import Connection, Inspector

revision: str = "0005_stage6"
down_revision: str | None = "0004_stage5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DEFAULT_CONTENT_FILTERS = {
    "forwards": False,
    "channel_posts": False,
    "stickers": False,
    "links": False,
    "auto_unpin_channel_comments": False,
    "sticker_packs": [],
}
DEFAULT_FACE_CONTROL = {
    "enabled": True,
    "captcha_enabled": True,
    "block_folder_invites": True,
    "captcha_timeout_seconds": 120,
    "medium_threshold": 40,
    "high_threshold": 70,
    "external_check_enabled": False,
    "external_providers": ["cas"],
}
DEFAULT_JOIN_REQUESTS = {"mode": "auto", "delay_minutes": 5}


def _inspector(bind: Connection) -> Inspector:
    return sa.inspect(bind)


def _has_table(bind: Connection, table: str) -> bool:
    return bool(_inspector(bind).has_table(table))


def _has_column(bind: Connection, table: str, column: str) -> bool:
    if not _has_table(bind, table):
        return False
    return column in {item["name"] for item in _inspector(bind).get_columns(table)}


def _has_index(bind: Connection, table: str, name: str) -> bool:
    if not _has_table(bind, table):
        return False
    return name in {
        item["name"] for item in _inspector(bind).get_indexes(table) if item.get("name") is not None
    }


def _add_column_if_missing(bind: Connection, table: str, column: sa.Column[Any]) -> None:
    if _has_table(bind, table) and not _has_column(bind, table, column.name):
        op.add_column(table, column)


def _create_index_if_missing(
    bind: Connection, table: str, name: str, columns: Sequence[str], *, unique: bool = False
) -> None:
    if _has_table(bind, table) and not _has_index(bind, table, name):
        op.create_index(name, table, list(columns), unique=unique)


def _json_default(value: Any) -> Any:
    encoded = json.dumps(value, ensure_ascii=False).replace("'", "''")
    return sa.text(f"'{encoded}'::json")


def _ensure_audience_events(bind: Connection) -> None:
    if not _has_table(bind, "audience_events"):
        op.create_table(
            "audience_events",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "org_id",
                sa.Integer(),
                sa.ForeignKey("organizations.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "chat_id",
                sa.Integer(),
                sa.ForeignKey("chats.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("platform", sa.String(length=30), nullable=False, server_default="telegram"),
            sa.Column("external_chat_id", sa.String(length=120), nullable=False, server_default=""),
            sa.Column("platform_user_id", sa.String(length=120), nullable=False),
            sa.Column("username", sa.String(length=120), nullable=True),
            sa.Column("invite_link", sa.String(length=500), nullable=True),
            sa.Column(
                "via_chat_folder_invite_link",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            ),
            sa.Column("risk_score", sa.Integer(), nullable=False, server_default=sa.text("0")),
            sa.Column(
                "risk_factors",
                sa.JSON(),
                nullable=False,
                server_default=_json_default([]),
            ),
            sa.Column("event_type", sa.String(length=30), nullable=False, server_default="join"),
            sa.Column("status", sa.String(length=20), nullable=False, server_default="joined"),
            sa.Column("joined_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("rolled_back_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
    for name, columns in (
        ("ix_audience_events_org_id", ["org_id"]),
        ("ix_audience_events_chat_id", ["chat_id"]),
        ("ix_audience_events_platform_user_id", ["platform_user_id"]),
        ("ix_audience_events_invite_link", ["invite_link"]),
        ("ix_audience_events_joined_at", ["joined_at"]),
        ("ix_audience_events_expires_at", ["expires_at"]),
    ):
        _create_index_if_missing(bind, "audience_events", name, columns)


def _ensure_join_requests(bind: Connection) -> None:
    if not _has_table(bind, "join_requests"):
        op.create_table(
            "join_requests",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "org_id",
                sa.Integer(),
                sa.ForeignKey("organizations.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "chat_id",
                sa.Integer(),
                sa.ForeignKey("chats.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("platform", sa.String(length=30), nullable=False, server_default="telegram"),
            sa.Column("platform_user_id", sa.String(length=120), nullable=False),
            sa.Column("username", sa.String(length=120), nullable=True),
            sa.Column("invite_link", sa.String(length=500), nullable=True),
            sa.Column("risk_score", sa.Integer(), nullable=False, server_default=sa.text("0")),
            sa.Column(
                "risk_factors",
                sa.JSON(),
                nullable=False,
                server_default=_json_default([]),
            ),
            sa.Column("status", sa.String(length=20), nullable=False, server_default="pending"),
            sa.Column("mode", sa.String(length=20), nullable=False, server_default="auto"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("available_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        )
    for name, columns in (
        ("ix_join_requests_org_id", ["org_id"]),
        ("ix_join_requests_chat_id", ["chat_id"]),
        ("ix_join_requests_platform_user_id", ["platform_user_id"]),
        ("ix_join_requests_expires_at", ["expires_at"]),
    ):
        _create_index_if_missing(bind, "join_requests", name, columns)


def _ensure_captcha_challenges(bind: Connection) -> None:
    if not _has_table(bind, "captcha_challenges"):
        op.create_table(
            "captcha_challenges",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "org_id",
                sa.Integer(),
                sa.ForeignKey("organizations.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "chat_id",
                sa.Integer(),
                sa.ForeignKey("chats.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("platform", sa.String(length=30), nullable=False, server_default="telegram"),
            sa.Column("platform_user_id", sa.String(length=120), nullable=False),
            sa.Column("username", sa.String(length=120), nullable=True),
            sa.Column("token_hash", sa.String(length=64), nullable=False),
            sa.Column("risk_score", sa.Integer(), nullable=False, server_default=sa.text("0")),
            sa.Column("status", sa.String(length=20), nullable=False, server_default="pending"),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        )
    for name, columns, unique in (
        ("ix_captcha_challenges_org_id", ["org_id"], False),
        ("ix_captcha_challenges_chat_id", ["chat_id"], False),
        ("ix_captcha_challenges_platform_user_id", ["platform_user_id"], False),
        ("ix_captcha_challenges_token_hash", ["token_hash"], True),
        ("ix_captcha_challenges_expires_at", ["expires_at"], False),
    ):
        _create_index_if_missing(bind, "captcha_challenges", name, columns, unique=unique)


def upgrade() -> None:
    bind = op.get_bind()

    _add_column_if_missing(
        bind,
        "chat_settings",
        sa.Column(
            "content_filters",
            sa.JSON(),
            nullable=False,
            server_default=_json_default(DEFAULT_CONTENT_FILTERS),
        ),
    )
    _add_column_if_missing(
        bind,
        "chat_settings",
        sa.Column(
            "face_control",
            sa.JSON(),
            nullable=False,
            server_default=_json_default(DEFAULT_FACE_CONTROL),
        ),
    )
    _add_column_if_missing(
        bind,
        "chat_settings",
        sa.Column(
            "join_requests",
            sa.JSON(),
            nullable=False,
            server_default=_json_default(DEFAULT_JOIN_REQUESTS),
        ),
    )
    _add_column_if_missing(
        bind,
        "chat_settings",
        sa.Column("lols_api_key_enc", sa.Text(), nullable=False, server_default=""),
    )
    _add_column_if_missing(
        bind,
        "chat_settings",
        sa.Column("ro_until", sa.DateTime(timezone=True), nullable=True),
    )

    _ensure_audience_events(bind)
    _ensure_join_requests(bind)
    _ensure_captcha_challenges(bind)


def downgrade() -> None:
    bind = op.get_bind()
    for table in ("captcha_challenges", "join_requests", "audience_events"):
        if _has_table(bind, table):
            op.drop_table(table)
    if _has_table(bind, "chat_settings"):
        existing = {item["name"] for item in _inspector(bind).get_columns("chat_settings")}
        for column in (
            "ro_until",
            "lols_api_key_enc",
            "join_requests",
            "face_control",
            "content_filters",
        ):
            if column in existing:
                op.drop_column("chat_settings", column)
