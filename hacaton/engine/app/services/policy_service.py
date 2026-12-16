"""Версионирование и снимки политики чата."""

from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.entities import Chat, ChatSettings, PolicyVersion


def policy_snapshot(chat: Chat, settings: ChatSettings) -> dict[str, Any]:
    """Снимок значимых полей политики чата для истории версий и кеша вердиктов."""
    return {
        "mode": chat.mode,
        "review_threshold": settings.review_threshold,
        "block_threshold": settings.block_threshold,
        "enabled_categories": deepcopy(list(settings.enabled_categories or [])),
        "custom_rules_text": settings.custom_rules_text or "",
        "rules_text": settings.rules_text or "",
        "stop_words": deepcopy(list(settings.stop_words or [])),
        "punishment_matrix": deepcopy(list(settings.punishment_matrix or [])),
        "link_policy": deepcopy(dict(settings.link_policy or {})),
        "antiraid": deepcopy(dict(settings.antiraid or {})),
        "admins": deepcopy(list(settings.admins or [])),
        "whitelist": deepcopy(list(settings.whitelist or [])),
        "lockdown": bool(settings.lockdown),
        "welcome_text": settings.welcome_text or "",
        "content_filters": deepcopy(dict(settings.content_filters or {})),
        "face_control": deepcopy(dict(settings.face_control or {})),
        "join_requests": deepcopy(dict(settings.join_requests or {})),
        "lols_api_key_configured": bool(settings.lols_api_key_enc),
        "ro_until": settings.ro_until.isoformat() if settings.ro_until else None,
    }


async def create_initial_policy_version(
    session: AsyncSession,
    chat: Chat,
    settings: ChatSettings,
    created_by_user_id: int | None = None,
) -> PolicyVersion:
    """Создать начальную версию политики (версия 1) идемпотентно."""
    if not chat.policy_version:
        chat.policy_version = 1
    stmt = select(PolicyVersion).where(
        PolicyVersion.chat_id == chat.id,
        PolicyVersion.version == 1,
    )
    existing = (await session.execute(stmt)).scalar_one_or_none()
    if existing is not None:
        return existing
    version = PolicyVersion(
        org_id=chat.org_id,
        chat_id=chat.id,
        version=1,
        config=policy_snapshot(chat, settings),
        created_by_user_id=created_by_user_id,
    )
    session.add(version)
    await session.flush()
    return version


async def bump_policy_version(
    session: AsyncSession,
    chat: Chat,
    settings: ChatSettings,
    created_by_user_id: int | None = None,
) -> PolicyVersion:
    """Увеличить версию политики чата и сохранить новый снимок."""
    stmt = select(func.max(PolicyVersion.version)).where(PolicyVersion.chat_id == chat.id)
    max_existing = (await session.execute(stmt)).scalar_one_or_none() or 0
    next_version = max(int(chat.policy_version or 0), int(max_existing)) + 1
    chat.policy_version = next_version
    version = PolicyVersion(
        org_id=chat.org_id,
        chat_id=chat.id,
        version=next_version,
        config=policy_snapshot(chat, settings),
        created_by_user_id=created_by_user_id,
    )
    session.add(version)
    await session.flush()
    return version


async def list_policy_versions(session: AsyncSession, chat_id: int) -> list[PolicyVersion]:
    """Список версий политики чата (сначала новые)."""
    stmt = (
        select(PolicyVersion)
        .where(PolicyVersion.chat_id == chat_id)
        .order_by(PolicyVersion.version.desc())
    )
    return list((await session.execute(stmt)).scalars().all())


POLICY_MUTABLE_FIELDS = (
    "review_threshold",
    "block_threshold",
    "enabled_categories",
    "custom_rules_text",
    "rules_text",
    "stop_words",
    "punishment_matrix",
    "link_policy",
    "antiraid",
    "admins",
    "whitelist",
    "lockdown",
    "welcome_text",
    "content_filters",
    "face_control",
    "join_requests",
)
POLICY_JSON_FIELDS = {
    "enabled_categories",
    "stop_words",
    "punishment_matrix",
    "link_policy",
    "antiraid",
    "admins",
    "whitelist",
    "content_filters",
    "face_control",
    "join_requests",
}


def export_policy_document(chat: Chat, settings: ChatSettings) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "kind": "easycontur.chat_policy",
        "chat": {
            "id": chat.id,
            "platform": chat.platform,
            "external_id": chat.external_id,
            "title": chat.title,
        },
        "policy_version": chat.policy_version,
        "config": policy_snapshot(chat, settings),
        "exported_at": datetime.now(UTC).isoformat(),
    }


def validate_policy_document(document: Any) -> dict[str, Any]:
    if not isinstance(document, dict):
        raise ValueError("Политика должна быть JSON-объектом")
    version = str(document.get("schema_version") or "")
    if version != "1.0":
        raise ValueError("Поддерживается только schema_version 1.0")
    config = document.get("config")
    if not isinstance(config, dict):
        raise ValueError("Отсутствует объект config")
    result: dict[str, Any] = {}
    for field in POLICY_MUTABLE_FIELDS:
        if field not in config:
            continue
        value = config[field]
        if field in {"review_threshold", "block_threshold"}:
            if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 100:
                raise ValueError(f"{field}: нужно число 0..100")
            result[field] = value
        elif field in POLICY_JSON_FIELDS:
            if not isinstance(
                value,
                list
                if field
                not in {
                    "link_policy",
                    "antiraid",
                    "content_filters",
                    "face_control",
                    "join_requests",
                }
                else dict,
            ):
                raise ValueError(f"{field}: некорректный тип")
            result[field] = deepcopy(value)
        elif field == "lockdown":
            if not isinstance(value, bool):
                raise ValueError("lockdown: нужен boolean")
            result[field] = value
        else:
            if not isinstance(value, str):
                raise ValueError(f"{field}: нужна строка")
            result[field] = value[:4000]
    if "mode" in config:
        mode = str(config["mode"])
        if mode not in {"off", "review", "auto"}:
            raise ValueError("mode: off, review или auto")
        result["mode"] = mode
    return result


def apply_policy_config(chat: Chat, settings: ChatSettings, values: dict[str, Any]) -> None:
    if "mode" in values:
        chat.mode = str(values["mode"])
    for field, value in values.items():
        if field == "mode":
            continue
        if field == "review_threshold":
            settings.review_threshold = int(value)
        elif field == "block_threshold":
            settings.block_threshold = int(value)
        elif field == "lockdown":
            settings.lockdown = bool(value)
        elif field in POLICY_MUTABLE_FIELDS:
            setattr(settings, field, deepcopy(value))


async def import_policy_document(
    session: AsyncSession,
    chat: Chat,
    settings: ChatSettings,
    document: Any,
    *,
    created_by_user_id: int | None = None,
) -> PolicyVersion | None:
    values = validate_policy_document(document)
    if not values:
        return None
    apply_policy_config(chat, settings, values)
    if settings.review_threshold > settings.block_threshold:
        raise ValueError("review_threshold не может быть больше block_threshold")
    return await bump_policy_version(session, chat, settings, created_by_user_id=created_by_user_id)


async def rollback_policy_version(
    session: AsyncSession,
    chat: Chat,
    settings: ChatSettings,
    *,
    version_id: int | None = None,
    target_version: int | None = None,
    preserve_admins: bool = False,
    created_by_user_id: int | None = None,
) -> PolicyVersion:
    stmt = select(PolicyVersion).where(
        PolicyVersion.chat_id == chat.id, PolicyVersion.org_id == chat.org_id
    )
    if version_id is not None:
        stmt = stmt.where(PolicyVersion.id == version_id)
    elif target_version is not None:
        stmt = stmt.where(PolicyVersion.version == int(target_version))
    else:
        raise ValueError("Нужен version_id или target_version")
    row = (await session.execute(stmt)).scalar_one_or_none()
    if row is None:
        raise LookupError("Версия политики не найдена")
    config = dict(row.config or {})
    if preserve_admins:
        config.pop("admins", None)
    values = validate_policy_document({"schema_version": "1.0", "config": config})
    apply_policy_config(chat, settings, values)
    return await bump_policy_version(session, chat, settings, created_by_user_id=created_by_user_id)
