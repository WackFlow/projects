"""Валидация сложных настроек чата (контент-фильтры, фейс-контроль, заявки)."""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException

from app.models.entities import (
    DEFAULT_CONTENT_FILTERS,
    DEFAULT_FACE_CONTROL,
    DEFAULT_JOIN_REQUESTS,
)


def validate_content_filters(value: Any, current: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise HTTPException(status_code=400, detail="content_filters: нужен объект")
    merged = {
        **DEFAULT_CONTENT_FILTERS,
        **current,
        "sticker_packs": list((current or {}).get("sticker_packs") or []),
    }
    bool_keys = {
        "forwards",
        "channel_posts",
        "stickers",
        "links",
        "auto_unpin_channel_comments",
    }
    for key, item in value.items():
        if key in bool_keys:
            if not isinstance(item, bool):
                raise HTTPException(status_code=400, detail=f"content_filters.{key}: bool")
            merged[key] = item
        elif key == "sticker_packs":
            if not isinstance(item, list) or any(not isinstance(pack, str) for pack in item):
                raise HTTPException(
                    status_code=400, detail="content_filters.sticker_packs: список строк"
                )
            merged["sticker_packs"] = [pack[:120] for pack in item][:100]
        else:
            raise HTTPException(status_code=400, detail=f"content_filters: неизвестный ключ {key}")
    return merged


def validate_face_control(value: Any, current: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise HTTPException(status_code=400, detail="face_control: нужен объект")
    merged = {
        **DEFAULT_FACE_CONTROL,
        **current,
        "external_providers": list((current or {}).get("external_providers") or ["cas"]),
    }
    bool_keys = {
        "enabled",
        "captcha_enabled",
        "block_folder_invites",
        "external_check_enabled",
    }
    for key, item in value.items():
        if key == "lols_api_key":
            continue
        if key in bool_keys:
            if not isinstance(item, bool):
                raise HTTPException(status_code=400, detail=f"face_control.{key}: bool")
            merged[key] = item
        elif key in {"medium_threshold", "high_threshold"}:
            if not isinstance(item, int) or isinstance(item, bool) or not 0 <= item <= 100:
                raise HTTPException(status_code=400, detail=f"face_control.{key}: 0..100")
            merged[key] = item
        elif key == "captcha_timeout_seconds":
            if not isinstance(item, int) or isinstance(item, bool) or not 15 <= item <= 900:
                raise HTTPException(
                    status_code=400, detail="face_control.captcha_timeout_seconds: 15..900"
                )
            merged[key] = item
        elif key == "external_providers":
            if not isinstance(item, list) or any(not isinstance(p, str) for p in item):
                raise HTTPException(
                    status_code=400, detail="face_control.external_providers: список строк"
                )
            allowed_providers = {"cas", "lols"}
            providers = [p.strip().lower() for p in item if p.strip()]
            if any(p not in allowed_providers for p in providers):
                raise HTTPException(status_code=400, detail="external_providers: cas или lols")
            merged["external_providers"] = providers
        else:
            raise HTTPException(status_code=400, detail=f"face_control: неизвестный ключ {key}")
    if int(merged["medium_threshold"]) > int(merged["high_threshold"]):
        raise HTTPException(
            status_code=400,
            detail="face_control.medium_threshold не может быть больше high_threshold",
        )
    return merged


def validate_join_requests(value: Any, current: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise HTTPException(status_code=400, detail="join_requests: нужен объект")
    merged = {**DEFAULT_JOIN_REQUESTS, **current}
    for key, item in value.items():
        if key == "mode":
            if item not in {"auto", "delayed", "manual"}:
                raise HTTPException(
                    status_code=400, detail="join_requests.mode: auto/delayed/manual"
                )
            merged["mode"] = item
        elif key == "delay_minutes":
            if not isinstance(item, int) or isinstance(item, bool) or not 0 <= item <= 1440:
                raise HTTPException(status_code=400, detail="join_requests.delay_minutes: 0..1440")
            merged["delay_minutes"] = item
        else:
            raise HTTPException(status_code=400, detail=f"join_requests: неизвестный ключ {key}")
    return merged
