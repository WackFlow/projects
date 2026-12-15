"""API сеток чатов: объединение площадок, массовая политика и gban."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AuthContext, require_editor, require_org
from app.db import get_db
from app.services import grid_service
from app.services.grid_service import GridError, GridNotFoundError

router = APIRouter(prefix="/api/panel")


class GridCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=500)
    chat_ids: list[int] = Field(default_factory=list, max_length=200)


class GridPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=500)
    chat_ids: list[int] | None = Field(default=None, max_length=200)


class GridPolicyApply(BaseModel):
    mode: str | None = None
    review_threshold: int | None = Field(default=None, ge=0, le=100)
    block_threshold: int | None = Field(default=None, ge=0, le=100)
    enabled_categories: list[str] | None = None
    custom_rules_text: str | None = Field(default=None, max_length=4000)
    rules_text: str | None = Field(default=None, max_length=10000)
    welcome_text: str | None = Field(default=None, max_length=4000)
    stop_words: list[str] | None = None
    punishment_matrix: list[dict[str, Any]] | None = None
    link_policy: dict[str, Any] | None = None
    antiraid: dict[str, Any] | None = None
    content_filters: dict[str, Any] | None = None
    face_control: dict[str, Any] | None = None
    join_requests: dict[str, Any] | None = None


class GridGbanRequest(BaseModel):
    user_id: str = Field(min_length=1, max_length=120)
    username: str | None = Field(default=None, max_length=120)
    reason: str = Field(default="Глобальный бан сетки", max_length=1000)


class GridGunbanRequest(BaseModel):
    user_id: str = Field(min_length=1, max_length=120)
    reason: str = Field(default="Снятие глобального бана сетки", max_length=500)


def _require_writable(ctx: AuthContext) -> None:
    if ctx.org is None:
        raise HTTPException(status_code=403, detail="Нет организации")
    if ctx.org.is_demo:
        raise HTTPException(
            status_code=403, detail="Демо-организация не может изменять сетки чатов"
        )


def _grid_http_error(exc: GridError) -> HTTPException:
    status_code = 404 if isinstance(exc, GridNotFoundError) else 400
    return HTTPException(status_code=status_code, detail=str(exc))


@router.get("/grids")
async def list_grids(
    ctx: AuthContext = Depends(require_org), session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    assert ctx.org is not None
    items = await grid_service.list_grids(session, ctx.org.id)
    return {"items": items}


@router.post("/grids")
async def create_grid(
    payload: GridCreate,
    ctx: AuthContext = Depends(require_editor),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    _require_writable(ctx)
    assert ctx.org is not None
    try:
        grid = await grid_service.create_grid(
            session,
            org_id=ctx.org.id,
            actor_user_id=ctx.user.id,
            name=payload.name,
            description=payload.description,
            chat_ids=payload.chat_ids,
        )
    except GridError as exc:
        raise _grid_http_error(exc) from exc
    await session.commit()
    return grid


@router.patch("/grids/{grid_id}")
async def update_grid(
    grid_id: int,
    payload: GridPatch,
    ctx: AuthContext = Depends(require_editor),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    _require_writable(ctx)
    assert ctx.org is not None
    fields = payload.model_dump(exclude_unset=True)
    try:
        grid = await grid_service.update_grid(
            session,
            org_id=ctx.org.id,
            actor_user_id=ctx.user.id,
            grid_id=grid_id,
            name=fields.get("name"),
            description=fields.get("description"),
            chat_ids=fields.get("chat_ids"),
        )
    except GridError as exc:
        raise _grid_http_error(exc) from exc
    await session.commit()
    return grid


@router.delete("/grids/{grid_id}")
async def delete_grid(
    grid_id: int,
    ctx: AuthContext = Depends(require_editor),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    _require_writable(ctx)
    assert ctx.org is not None
    try:
        result = await grid_service.delete_grid(
            session,
            org_id=ctx.org.id,
            actor_user_id=ctx.user.id,
            grid_id=grid_id,
        )
    except GridError as exc:
        raise _grid_http_error(exc) from exc
    await session.commit()
    return result


@router.post("/grids/{grid_id}/apply-policy")
async def apply_grid_policy(
    grid_id: int,
    payload: GridPolicyApply,
    ctx: AuthContext = Depends(require_editor),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    _require_writable(ctx)
    assert ctx.org is not None
    fields = payload.model_dump(exclude_unset=True, exclude_none=True)
    try:
        result = await grid_service.apply_grid_policy(
            session,
            org_id=ctx.org.id,
            actor_user_id=ctx.user.id,
            grid_id=grid_id,
            fields=fields,
        )
    except GridError as exc:
        raise _grid_http_error(exc) from exc
    await session.commit()
    return result


@router.post("/grids/{grid_id}/gban")
async def gban_grid(
    grid_id: int,
    payload: GridGbanRequest,
    ctx: AuthContext = Depends(require_editor),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    _require_writable(ctx)
    assert ctx.org is not None
    try:
        result = await grid_service.grid_gban(
            session,
            org_id=ctx.org.id,
            actor_user_id=ctx.user.id,
            grid_id=grid_id,
            user_id=payload.user_id,
            username=payload.username,
            reason=payload.reason,
        )
    except GridError as exc:
        raise _grid_http_error(exc) from exc
    await session.commit()
    return result


@router.post("/grids/{grid_id}/gunban")
async def gunban_grid(
    grid_id: int,
    payload: GridGunbanRequest,
    ctx: AuthContext = Depends(require_editor),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    _require_writable(ctx)
    assert ctx.org is not None
    try:
        result = await grid_service.grid_gunban(
            session,
            org_id=ctx.org.id,
            actor_user_id=ctx.user.id,
            grid_id=grid_id,
            user_id=payload.user_id,
            reason=payload.reason,
        )
    except GridError as exc:
        raise _grid_http_error(exc) from exc
    await session.commit()
    return result
