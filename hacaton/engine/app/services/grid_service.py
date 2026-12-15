"""Сетки чатов (папки площадок): CRUD, массовая политика и gban с журналом."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.entities import (
    ActionExecution,
    BlacklistEntry,
    Chat,
    Network,
)
from app.pipeline.normalize import mask_pii
from app.services.audience_service import enqueue_action
from app.services.chat_validation import (
    validate_content_filters,
    validate_face_control,
    validate_join_requests,
)
from app.services.event_service import ensure_settings
from app.services.policy_service import bump_policy_version
from app.services.stats import audit

ALLOWED_CATEGORIES: frozenset[str] = frozenset(
    {"PHISHING", "RECRUITMENT", "SCAM", "SPAM", "TOXICITY", "RULES"}
)
ALLOWED_MODES: frozenset[str] = frozenset({"off", "review", "auto"})
POLICY_FIELDS: frozenset[str] = frozenset(
    {
        "mode",
        "review_threshold",
        "block_threshold",
        "enabled_categories",
        "custom_rules_text",
        "rules_text",
        "welcome_text",
        "stop_words",
        "punishment_matrix",
        "link_policy",
        "antiraid",
        "content_filters",
        "face_control",
        "join_requests",
    }
)


class GridError(ValueError):
    """Ошибка валидации или доступа к сетке чатов."""


class GridNotFoundError(GridError):
    """Сетка не найдена в организации."""


def _grid_dict(grid: Network, chats: Sequence[Chat]) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    for chat in chats:
        settings = ensure_settings(chat)
        items.append(
            {
                "id": chat.id,
                "platform": chat.platform,
                "external_id": chat.external_id,
                "title": chat.title,
                "mode": chat.mode,
                "policy_version": chat.policy_version,
                "review_threshold": settings.review_threshold,
                "block_threshold": settings.block_threshold,
                "enabled_categories": list(settings.enabled_categories or []),
            }
        )
    return {
        "id": grid.id,
        "name": grid.name,
        "description": grid.description or "",
        "created_at": grid.created_at.isoformat() if grid.created_at else None,
        "chats_count": len(items),
        "chats": items,
        "modes": sorted({item["mode"] for item in items}),
    }


async def _load_org_chats(
    session: AsyncSession, org_id: int, chat_ids: Sequence[int]
) -> list[Chat]:
    unique_ids: list[int] = []
    for raw in chat_ids:
        chat_id = int(raw)
        if chat_id not in unique_ids:
            unique_ids.append(chat_id)
    if not unique_ids:
        return []
    rows = list(
        (
            await session.execute(
                select(Chat)
                .options(selectinload(Chat.settings))
                .where(Chat.org_id == org_id, Chat.id.in_(unique_ids))
            )
        )
        .scalars()
        .all()
    )
    by_id = {chat.id: chat for chat in rows}
    missing = [chat_id for chat_id in unique_ids if chat_id not in by_id]
    if missing:
        raise GridError(f"Чаты не найдены в организации: {', '.join(map(str, missing))}")
    return [by_id[chat_id] for chat_id in unique_ids if chat_id in by_id]


async def _owned_grid(session: AsyncSession, org_id: int, grid_id: int) -> Network:
    grid = await session.get(Network, grid_id)
    if grid is None or grid.org_id != org_id:
        raise GridNotFoundError("Сетка чатов не найдена")
    return grid


async def _grid_chats(session: AsyncSession, org_id: int, grid_id: int) -> list[Chat]:
    return list(
        (
            await session.execute(
                select(Chat)
                .options(selectinload(Chat.settings))
                .where(Chat.org_id == org_id, Chat.network_id == grid_id)
                .order_by(Chat.id)
            )
        )
        .scalars()
        .all()
    )


async def _validate_name(
    session: AsyncSession, org_id: int, name: str, *, exclude_id: int | None = None
) -> str:
    cleaned = name.strip()
    if not cleaned:
        raise GridError("Название сетки не может быть пустым")
    if len(cleaned) > 200:
        raise GridError("Название сетки слишком длинное")
    stmt = select(Network).where(
        Network.org_id == org_id,
        func.lower(Network.name) == cleaned.lower(),
    )
    if exclude_id is not None:
        stmt = stmt.where(Network.id != exclude_id)
    existing = (await session.execute(stmt)).scalar_one_or_none()
    if existing is not None:
        raise GridError("Сетка с таким названием уже есть")
    return cleaned


async def list_grids(session: AsyncSession, org_id: int) -> list[dict[str, Any]]:
    grids = list(
        (
            await session.execute(
                select(Network).where(Network.org_id == org_id).order_by(Network.id)
            )
        )
        .scalars()
        .all()
    )
    chats = list(
        (
            await session.execute(
                select(Chat)
                .options(selectinload(Chat.settings))
                .where(Chat.org_id == org_id)
                .order_by(Chat.id)
            )
        )
        .scalars()
        .all()
    )
    by_grid: dict[int, list[Chat]] = defaultdict(list)
    for chat in chats:
        if chat.network_id is not None:
            by_grid[chat.network_id].append(chat)
    return [_grid_dict(grid, by_grid.get(grid.id, [])) for grid in grids]


async def create_grid(
    session: AsyncSession,
    *,
    org_id: int,
    actor_user_id: int,
    name: str,
    description: str = "",
    chat_ids: Sequence[int] = (),
) -> dict[str, Any]:
    clean_name = await _validate_name(session, org_id, name)
    chats = await _load_org_chats(session, org_id, chat_ids)
    grid = Network(
        org_id=org_id,
        name=clean_name,
        description=(description or "").strip()[:500],
    )
    session.add(grid)
    await session.flush()
    for chat in chats:
        chat.network_id = grid.id
        settings = ensure_settings(chat)
        await bump_policy_version(session, chat, settings, created_by_user_id=actor_user_id)
    await audit(
        session,
        org_id=org_id,
        actor_user_id=actor_user_id,
        action="grid.create",
        details={"grid_id": grid.id, "name": grid.name, "chat_ids": [chat.id for chat in chats]},
    )
    await session.flush()
    return _grid_dict(grid, chats)


async def update_grid(
    session: AsyncSession,
    *,
    org_id: int,
    actor_user_id: int,
    grid_id: int,
    name: str | None = None,
    description: str | None = None,
    chat_ids: Sequence[int] | None = None,
) -> dict[str, Any]:
    grid = await _owned_grid(session, org_id, grid_id)
    if name is not None:
        grid.name = await _validate_name(session, org_id, name, exclude_id=grid.id)
    if description is not None:
        grid.description = description.strip()[:500]
    if chat_ids is not None:
        targets = await _load_org_chats(session, org_id, chat_ids)
        target_ids = {chat.id for chat in targets}
        current = await _grid_chats(session, org_id, grid.id)
        for chat in current:
            if chat.id not in target_ids:
                chat.network_id = None
                settings = ensure_settings(chat)
                await bump_policy_version(session, chat, settings, created_by_user_id=actor_user_id)
        for chat in targets:
            if chat.network_id != grid.id:
                chat.network_id = grid.id
                settings = ensure_settings(chat)
                await bump_policy_version(session, chat, settings, created_by_user_id=actor_user_id)
    await audit(
        session,
        org_id=org_id,
        actor_user_id=actor_user_id,
        action="grid.update",
        details={
            "grid_id": grid.id,
            "name": grid.name,
            "chat_ids": list(chat_ids) if chat_ids is not None else None,
        },
    )
    await session.flush()
    chats = await _grid_chats(session, org_id, grid.id)
    return _grid_dict(grid, chats)


async def delete_grid(
    session: AsyncSession, *, org_id: int, actor_user_id: int, grid_id: int
) -> dict[str, Any]:
    grid = await _owned_grid(session, org_id, grid_id)
    chats = await _grid_chats(session, org_id, grid.id)
    for chat in chats:
        chat.network_id = None
        settings = ensure_settings(chat)
        await bump_policy_version(session, chat, settings, created_by_user_id=actor_user_id)
    detached_ids = [chat.id for chat in chats]
    await session.delete(grid)
    await audit(
        session,
        org_id=org_id,
        actor_user_id=actor_user_id,
        action="grid.delete",
        details={"grid_id": grid_id, "detached_chat_ids": detached_ids},
    )
    await session.flush()
    return {"ok": True, "id": grid_id, "detached_chat_ids": detached_ids}


def _validate_policy_fields(fields: dict[str, Any]) -> dict[str, Any]:
    unknown = sorted(set(fields) - POLICY_FIELDS)
    if unknown:
        raise GridError(f"Неизвестные поля политики: {', '.join(unknown)}")
    clean: dict[str, Any] = {}
    if "mode" in fields:
        mode = str(fields["mode"])
        if mode not in ALLOWED_MODES:
            raise GridError("Режим: off, review или auto")
        clean["mode"] = mode
    for key in ("review_threshold", "block_threshold"):
        if key in fields:
            value = fields[key]
            if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 100:
                raise GridError(f"{key}: нужно число 0..100")
            clean[key] = value
    if "enabled_categories" in fields:
        raw = fields["enabled_categories"]
        if not isinstance(raw, list) or any(not isinstance(item, str) for item in raw):
            raise GridError("enabled_categories: список строк")
        categories: list[str] = []
        for item in raw:
            code = item.strip().upper()
            if code not in ALLOWED_CATEGORIES:
                raise GridError(f"enabled_categories: неизвестная категория {item}")
            if code not in categories:
                categories.append(code)
        if not categories:
            raise GridError("enabled_categories: выберите хотя бы одну категорию")
        clean["enabled_categories"] = categories
    for key, limit in (
        ("custom_rules_text", 4000),
        ("rules_text", 10000),
        ("welcome_text", 4000),
    ):
        if key in fields:
            value = fields[key]
            if not isinstance(value, str):
                raise GridError(f"{key}: нужна строка")
            if len(value) > limit:
                raise GridError(f"{key}: слишком длинное значение")
            clean[key] = value
    if "stop_words" in fields:
        raw = fields["stop_words"]
        if not isinstance(raw, list) or any(not isinstance(item, str) for item in raw):
            raise GridError("stop_words: список строк")
        clean["stop_words"] = [item.strip().lower() for item in raw if item.strip()][:200]
    if "punishment_matrix" in fields:
        raw = fields["punishment_matrix"]
        if not isinstance(raw, list) or any(not isinstance(item, dict) for item in raw):
            raise GridError("punishment_matrix: список объектов")
        clean["punishment_matrix"] = raw
    if "link_policy" in fields:
        if not isinstance(fields["link_policy"], dict):
            raise GridError("link_policy: нужен объект")
        clean["link_policy"] = fields["link_policy"]
    if "antiraid" in fields:
        if not isinstance(fields["antiraid"], dict):
            raise GridError("antiraid: нужен объект")
        clean["antiraid"] = fields["antiraid"]
    return clean


async def apply_grid_policy(
    session: AsyncSession,
    *,
    org_id: int,
    actor_user_id: int,
    grid_id: int,
    fields: dict[str, Any],
) -> dict[str, Any]:
    grid = await _owned_grid(session, org_id, grid_id)
    clean = _validate_policy_fields(fields)
    if not clean:
        raise GridError("Укажите хотя бы одно поле политики")
    if (
        "review_threshold" in clean
        and "block_threshold" in clean
        and clean["review_threshold"] > clean["block_threshold"]
    ):
        raise GridError("review_threshold не может быть больше block_threshold")
    chats = await _grid_chats(session, org_id, grid.id)
    if not chats:
        raise GridError("В сетке нет чатов")
    execution_ids: list[int] = []
    policy_versions: dict[str, int] = {}
    for chat in chats:
        settings = ensure_settings(chat)
        new_review = int(clean.get("review_threshold", settings.review_threshold))
        new_block = int(clean.get("block_threshold", settings.block_threshold))
        if new_review > new_block:
            raise GridError(
                f"Чат #{chat.id}: review_threshold не может быть больше block_threshold"
            )
        if "mode" in clean:
            chat.mode = clean["mode"]
        for key, value in clean.items():
            if key == "mode":
                continue
            if key == "content_filters":
                value = validate_content_filters(value, dict(settings.content_filters or {}))
            elif key == "face_control":
                value = validate_face_control(value, dict(settings.face_control or {}))
            elif key == "join_requests":
                value = validate_join_requests(value, dict(settings.join_requests or {}))
            setattr(settings, key, value)
        await bump_policy_version(session, chat, settings, created_by_user_id=actor_user_id)
        execution = ActionExecution(
            org_id=org_id,
            chat_id=chat.id,
            incident_id=None,
            platform=chat.platform,
            external_chat_id=chat.external_id,
            message_id=None,
            action_type="grid_apply_policy",
            verdict={
                "source": "panel_grid",
                "grid_id": grid.id,
                "actor_user_id": actor_user_id,
                "fields": sorted(clean),
            },
            attempt={"fields": sorted(clean), "chat_id": chat.external_id},
            result={"ok": True, "applied": True, "policy_version": chat.policy_version},
            ok=True,
            status="completed",
            max_attempts=1,
        )
        session.add(execution)
        await session.flush()
        execution_ids.append(execution.id)
        policy_versions[str(chat.id)] = chat.policy_version
    await audit(
        session,
        org_id=org_id,
        actor_user_id=actor_user_id,
        action="grid.apply_policy",
        details={
            "grid_id": grid.id,
            "fields": sorted(clean),
            "chat_ids": [chat.id for chat in chats],
            "execution_ids": execution_ids,
        },
    )
    await session.flush()
    return {
        "ok": True,
        "grid_id": grid.id,
        "applied": len(chats),
        "fields": sorted(clean),
        "chat_ids": [chat.id for chat in chats],
        "policy_versions": policy_versions,
        "execution_ids": execution_ids,
    }


async def grid_gban(
    session: AsyncSession,
    *,
    org_id: int,
    actor_user_id: int,
    grid_id: int,
    user_id: str,
    username: str | None = None,
    reason: str = "Глобальный бан сетки",
) -> dict[str, Any]:
    grid = await _owned_grid(session, org_id, grid_id)
    value = (user_id or "").strip().lstrip("@")
    if not value:
        raise GridError("Укажите пользователя (id или @username)")
    clean_reason = (reason or "Глобальный бан сетки").strip()[:1000]
    chats = await _grid_chats(session, org_id, grid.id)
    if not chats:
        raise GridError("В сетке нет чатов")
    from app.services.identity_service import resolve_identity_aliases_any

    aliases = await resolve_identity_aliases_any(session, org_id, value)
    existing_entries = list(
        (
            await session.execute(
                select(BlacklistEntry).where(
                    BlacklistEntry.scope == "network",
                    BlacklistEntry.org_id == org_id,
                    BlacklistEntry.network_id == grid.id,
                    BlacklistEntry.kind == "user",
                    BlacklistEntry.value.in_(aliases),
                )
            )
        )
        .scalars()
        .all()
    )
    entry = existing_entries[0] if existing_entries else None
    if entry is None:
        entry = BlacklistEntry(
            scope="network",
            org_id=org_id,
            network_id=grid.id,
            kind="user",
            value=value,
            reason=clean_reason,
        )
        session.add(entry)
        await session.flush()
    else:
        entry.reason = clean_reason
    for alias in sorted(aliases):
        if alias == entry.value:
            continue
        exists = any(item.value == alias for item in existing_entries)
        if not exists:
            session.add(
                BlacklistEntry(
                    scope="network",
                    org_id=org_id,
                    network_id=grid.id,
                    kind="user",
                    value=alias,
                    reason=clean_reason,
                )
            )
    await session.flush()
    safe_reason = mask_pii(clean_reason)[:500]
    execution_ids: list[int] = []
    for chat in chats:
        execution = await enqueue_action(
            session,
            org_id=org_id,
            chat=chat,
            action_type="ban",
            action_payload={
                "type": "ban",
                "user_id": value,
                "text": safe_reason,
                "params": {},
            },
            chat_external_id=chat.external_id,
            verdict={
                "source": "panel_grid_gban",
                "grid_id": grid.id,
                "actor_user_id": actor_user_id,
                "reason": safe_reason,
                "blacklist_entry_id": entry.id,
            },
            attempt_extra={
                "source": "panel_grid_gban",
                "grid_id": grid.id,
                "username": username,
            },
        )
        execution_ids.append(execution.id)
    await audit(
        session,
        org_id=org_id,
        actor_user_id=actor_user_id,
        action="grid.gban",
        details={
            "grid_id": grid.id,
            "user_id": value,
            "blacklist_entry_id": entry.id,
            "chat_ids": [chat.id for chat in chats],
            "execution_ids": execution_ids,
        },
    )
    await session.flush()
    return {
        "ok": True,
        "grid_id": grid.id,
        "user_id": value,
        "blacklist_entry_id": entry.id,
        "executions": len(execution_ids),
        "execution_ids": execution_ids,
    }


async def grid_gunban(
    session: AsyncSession,
    *,
    org_id: int,
    actor_user_id: int,
    grid_id: int,
    user_id: str,
    reason: str = "Снятие глобального бана сетки",
) -> dict[str, Any]:
    grid = await _owned_grid(session, org_id, grid_id)
    value = (user_id or "").strip().lstrip("@")
    if not value:
        raise GridError("Укажите пользователя (id или @username)")
    from app.services.identity_service import resolve_identity_aliases_any

    aliases = await resolve_identity_aliases_any(session, org_id, value)
    entries = list(
        (
            await session.execute(
                select(BlacklistEntry).where(
                    BlacklistEntry.scope == "network",
                    BlacklistEntry.org_id == org_id,
                    BlacklistEntry.network_id == grid.id,
                    BlacklistEntry.kind == "user",
                    BlacklistEntry.value.in_(aliases),
                )
            )
        )
        .scalars()
        .all()
    )
    for entry in entries:
        await session.delete(entry)
    chats = await _grid_chats(session, org_id, grid.id)
    clean_reason = reason.strip()[:500]
    execution_ids: list[int] = []
    for chat in chats:
        execution = await enqueue_action(
            session,
            org_id=org_id,
            chat=chat,
            action_type="unban",
            action_payload={"type": "unban", "user_id": value, "text": clean_reason, "params": {}},
            chat_external_id=chat.external_id,
            verdict={
                "source": "panel_grid_gunban",
                "grid_id": grid.id,
                "actor_user_id": actor_user_id,
            },
            attempt_extra={"source": "panel_grid_gunban", "grid_id": grid.id},
        )
        execution_ids.append(execution.id)
    await audit(
        session,
        org_id=org_id,
        actor_user_id=actor_user_id,
        action="grid.gunban",
        details={
            "grid_id": grid.id,
            "user_id": value,
            "removed_entries": len(entries),
            "execution_ids": execution_ids,
        },
    )
    await session.flush()
    return {
        "ok": True,
        "grid_id": grid.id,
        "user_id": value,
        "removed_entries": len(entries),
        "executions": len(execution_ids),
        "execution_ids": execution_ids,
    }
