"""Organization-owned provider credentials and superadmin revocation."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AuthContext, require_approved, require_full_org, require_superadmin
from app.cache.base import get_cache
from app.core.security import encrypt_secret
from app.db import get_db
from app.models.entities import Organization
from app.services import byok
from app.services.stats import audit

router = APIRouter(prefix="/api/panel")
Owner = Annotated[AuthContext, Depends(require_full_org)]
Admin = Annotated[AuthContext, Depends(require_superadmin)]
DB = Annotated[AsyncSession, Depends(get_db)]
ModelID = Annotated[str, Field(max_length=120, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/-]*$")]


class ProviderSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    provider: Literal["openai", "openrouter", "nanogpt"]
    api_key: SecretStr | None = None
    text_model: ModelID
    vision_model: ModelID | None = None
    stt_model: ModelID | None = None

    def credential(self, org: Organization) -> str:
        previous = byok.saved_key(org.byok_key_enc)
        if self.api_key is not None:
            key = self.api_key.get_secret_value()
        elif self.provider == org.byok_provider:
            key = previous
        else:
            key = ""
        if not byok.KEY_PATTERN.fullmatch(key) or not key.strip("*"):
            raise HTTPException(422, "Укажите действительный ключ провайдера")
        for model in (self.text_model, self.vision_model, self.stt_model):
            if model and (key in model or (previous and previous in model)):
                raise HTTPException(422, "Некорректное имя модели")
        return key


class PublicSettings(BaseModel):
    configured: bool
    key_masked: str | None = None
    provider: str | None = None
    text_model: str | None = None
    vision_model: str | None = None
    stt_model: str | None = None


def public(org: Organization) -> PublicSettings:
    if not org.byok_key_enc:
        return PublicSettings(configured=False)
    return PublicSettings(
        configured=True,
        key_masked="••••••••",
        provider=org.byok_provider,
        text_model=org.byok_text_model,
        vision_model=org.byok_vision_model,
        stt_model=org.byok_stt_model,
    )


async def target(session: AsyncSession, org_id: int, *, lock: bool = False) -> Organization:
    org = await session.get(Organization, org_id, with_for_update=lock, populate_existing=lock)
    if org is None:
        raise HTTPException(404, "Организация не найдена")
    return org


@router.get("/byok")
async def read_settings(ctx: Owner) -> PublicSettings:
    assert ctx.org is not None
    require_approved(ctx.org)
    return public(ctx.org)


@router.put("/byok")
async def save_settings(payload: ProviderSettings, ctx: Owner, session: DB) -> PublicSettings:
    assert ctx.org is not None
    org = await target(session, ctx.org.id, lock=True)
    require_approved(org)
    key = payload.credential(org)
    org.byok_key_enc = encrypt_secret(key)
    org.byok_provider = payload.provider
    org.byok_text_model = payload.text_model
    org.byok_vision_model = payload.vision_model
    org.byok_stt_model = payload.stt_model
    await audit(session, org_id=org.id, actor_user_id=ctx.user.id, action="byok.save")
    await session.commit()
    return public(org)


@router.post("/byok/test")
async def test_settings(
    ctx: Owner, session: DB, payload: ProviderSettings | dict[str, object] | None = None
) -> dict[str, bool]:
    org = ctx.org
    assert org is not None
    require_approved(org)
    if isinstance(payload, ProviderSettings):
        provider, key = payload.provider, payload.credential(org)
    elif not payload and org.byok_provider in byok.BASE_URLS:
        provider, key = org.byok_provider, byok.saved_key(org.byok_key_enc)
    else:
        raise HTTPException(422, "Проверьте настройки провайдера")
    if await get_cache().incr(f"byok:probe:{org.id}", 60) > 10:
        raise HTTPException(429, "Слишком много проверок")
    ok = bool(key) and await byok.probe(provider, key)
    await audit(
        session, org_id=org.id, actor_user_id=ctx.user.id, action="byok.test", details={"ok": ok}
    )
    await session.commit()
    return {"ok": ok}


async def clear(org: Organization, ctx: AuthContext, session: AsyncSession) -> PublicSettings:
    org.byok_key_enc = org.byok_provider = None
    org.byok_text_model = org.byok_vision_model = org.byok_stt_model = None
    await audit(session, org_id=org.id, actor_user_id=ctx.user.id, action="byok.remove")
    await session.commit()
    return public(org)


@router.delete("/byok")
async def remove_settings(ctx: Owner, session: DB) -> PublicSettings:
    assert ctx.org is not None
    org = await target(session, ctx.org.id, lock=True)
    require_approved(org)
    return await clear(org, ctx, session)


@router.get("/admin/organizations/{org_id}/byok")
async def inspect_settings(org_id: int, ctx: Admin, session: DB) -> PublicSettings:
    return public(await target(session, org_id))


@router.delete("/admin/organizations/{org_id}/byok")
async def revoke_settings(org_id: int, ctx: Admin, session: DB) -> PublicSettings:
    return await clear(await target(session, org_id, lock=True), ctx, session)
