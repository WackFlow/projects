"""API outbox действий: сводка очереди, dead-инспекция и requeue (панель/суперадмин)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AuthContext, require_editor, require_org, require_superadmin
from app.db import get_db
from app.services.action_outbox import (
    OutboxConflictError,
    OutboxNotFoundError,
    list_dead_actions,
    outbox_summary,
    requeue_dead_action,
)
from app.services.stats import audit

router = APIRouter(prefix="/api/panel", tags=["actions"])


@router.get("/outbox/summary")
async def panel_outbox_summary(
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    assert ctx.org is not None
    return await outbox_summary(session, org_id=ctx.org.id)


@router.get("/outbox/dead")
async def panel_outbox_dead(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    assert ctx.org is not None
    return await list_dead_actions(session, org_id=ctx.org.id, limit=limit, offset=offset)


@router.post("/outbox/{execution_id}/requeue")
async def panel_outbox_requeue(
    execution_id: int,
    ctx: AuthContext = Depends(require_editor),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    assert ctx.org is not None
    try:
        execution = await requeue_dead_action(session, execution_id, org_id=ctx.org.id)
    except OutboxNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except OutboxConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await audit(
        session,
        org_id=ctx.org.id,
        actor_user_id=ctx.user.id,
        action="action.requeue",
        details={
            "execution_id": execution.id,
            "previous_dead_reason": (execution.diagnostics or {}).get("previous_dead_reason"),
        },
    )
    await session.commit()
    return {
        "ok": True,
        "id": execution.id,
        "status": execution.status,
        "idempotency_key": execution.idempotency_key,
    }


@router.get("/superadmin/outbox")
async def superadmin_outbox(
    dead_limit: int = Query(default=50, ge=1, le=200),
    ctx: AuthContext = Depends(require_superadmin),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    summary = await outbox_summary(session)
    dead = await list_dead_actions(session, limit=dead_limit)
    return {"summary": summary, "dead": dead["items"], "dead_total": dead["total"]}


@router.post("/superadmin/outbox/{execution_id}/requeue")
async def superadmin_outbox_requeue(
    execution_id: int,
    ctx: AuthContext = Depends(require_superadmin),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    try:
        execution = await requeue_dead_action(session, execution_id)
    except OutboxNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except OutboxConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await audit(
        session,
        org_id=execution.org_id,
        actor_user_id=ctx.user.id,
        actor_type="superadmin",
        action="superadmin.action_requeue",
        details={
            "execution_id": execution.id,
            "org_id": execution.org_id,
            "previous_dead_reason": (execution.diagnostics or {}).get("previous_dead_reason"),
        },
    )
    await session.commit()
    return {
        "ok": True,
        "id": execution.id,
        "org_id": execution.org_id,
        "status": execution.status,
        "idempotency_key": execution.idempotency_key,
    }
