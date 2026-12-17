"""Organization-owned provider credentials and superadmin revocation."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AuthContext, require_approved, require_full_org, require_superadmin
from app.cache.base import get_cache
from app.core.security import encrypt_secret
from app.db import get_db
from app.models.entities import Organization
from app.services import byok
from app.services.settings import get_llm_config
from app.services.stats import audit

router = APIRouter(prefix="/api/panel")
Owner = Annotated[AuthContext, Depends(require_full_org)]
Admin = Annotated[AuthContext, Depends(require_superadmin)]
DB = Annotated[AsyncSession, Depends(get_db)]
ModelID = Annotated[str, Field(max_length=120, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/-]*$")]


class Connection(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    protocol: Literal["openai", "anthropic"]
    base_url: str = Field(max_length=300)
    api_key: SecretStr | None = None

    @field_validator("base_url")
    @classmethod
    def normalized(cls, url: str) -> str:
        return byok.normalize_base(url)

    def credential(self, org: Organization) -> str:
        previous = byok.saved_key(org.byok_key_enc)
        if self.api_key is not None:
            key = self.api_key.get_secret_value()
        elif (self.protocol, self.base_url) == byok.connection(org):
            key = previous
        else:
            key = ""
        if not byok.KEY_PATTERN.fullmatch(key) or not key.strip("*"):
            raise HTTPException(422, "Укажите действительный ключ провайдера")
        for value in self.model_dump(exclude={"api_key"}).values():
            if isinstance(value, str) and any(
                secret and secret.lower() in value.lower() for secret in (key, previous)
            ):
                raise HTTPException(422, "Проверьте URL и названия моделей")
        return key


class ProtocolSettings(Connection):
    enabled: bool = False
    text_model: ModelID
    vision_model: ModelID | None = None
    stt_model: ModelID | None = None


class ProviderSettings(BaseModel):
    """Shipped preset-only clients; never accept a custom destination here."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    provider: Literal["openai", "openrouter", "nanogpt"]
    api_key: SecretStr | None = None
    text_model: ModelID
    vision_model: ModelID | None = None
    stt_model: ModelID | None = None

    def settings(self) -> ProtocolSettings:
        return ProtocolSettings(
            protocol="openai",
            base_url=byok.BASE_URLS[self.provider],
            enabled=True,
            **self.model_dump(exclude={"provider"}),
        )


class PublicSettings(BaseModel):
    configured: bool
    enabled: bool = False
    protocol: str | None = None
    base_url: str | None = None
    key_masked: str | None = None
    provider: str | None = None
    text_model: str | None = None
    vision_model: str | None = None
    stt_model: str | None = None


async def public(session: AsyncSession, org: Organization) -> PublicSettings:
    if not (
        org.byok_key_enc or org.byok_provider or org.llm_api_key_enc or org.llm_strong_api_key_enc
    ):
        return PublicSettings(configured=False)
    protocol, base = byok.connection(org)
    cfg = await get_llm_config(session, org.id)
    return PublicSettings(
        configured=True,
        enabled=cfg.enabled,
        protocol=protocol or None,
        base_url=base or None,
        key_masked="••••••••",
        provider=org.byok_provider if org.byok_provider in byok.BASE_URLS else protocol or None,
        text_model=org.byok_text_model or org.llm_model,
        vision_model=org.byok_vision_model,
        stt_model=org.byok_stt_model,
    )


async def target(session: AsyncSession, org_id: int, *, lock: bool = False) -> Organization:
    org = await session.get(Organization, org_id, with_for_update=lock, populate_existing=lock)
    if org is None:
        raise HTTPException(404, "Организация не найдена")
    return org


@router.get("/byok")
async def read_settings(ctx: Owner, session: DB) -> PublicSettings:
    assert ctx.org is not None
    require_approved(ctx.org)
    return await public(session, ctx.org)


@router.post("/byok/models")
async def list_models(payload: Connection, ctx: Owner) -> dict[str, list[str]]:
    org = ctx.org
    assert org is not None
    require_approved(org)
    key = payload.credential(org)
    if await get_cache().incr(f"byok:probe:{org.id}", 60) > 10:
        raise HTTPException(429, "Слишком много запросов. Повторите через минуту")
    try:
        items = await byok.models(payload.protocol, payload.base_url, key)
    except Exception:
        raise HTTPException(
            502, "Не удалось загрузить модели. Проверьте протокол, URL и ключ"
        ) from None
    return {"models": items}


def clear_routes(org: Organization) -> None:
    org.llm_enabled = False
    org.llm_provider = org.llm_base_url = org.llm_model = org.llm_api_key_enc = None
    org.llm_strong_provider = org.llm_strong_base_url = None
    org.llm_strong_model = org.llm_strong_api_key_enc = None
    org.byok_key_enc = org.byok_provider = None
    org.byok_text_model = org.byok_vision_model = org.byok_stt_model = None


@router.put("/byok")
async def save_settings(
    payload: ProtocolSettings | ProviderSettings, ctx: Owner, session: DB
) -> PublicSettings:
    assert ctx.org is not None
    org = await target(session, ctx.org.id, lock=True)
    require_approved(org)
    config = payload.settings() if isinstance(payload, ProviderSettings) else payload
    key = config.credential(org)
    if config.protocol == "anthropic" and config.stt_model:
        raise HTTPException(422, "Протокол Anthropic не поддерживает распознавание речи")
    clear_routes(org)
    org.llm_enabled = config.enabled
    org.byok_key_enc = encrypt_secret(key)
    if isinstance(payload, ProviderSettings):
        org.byok_provider = payload.provider
    else:
        org.byok_provider = f"protocol:{config.protocol}"
        org.llm_base_url = config.base_url
    org.byok_text_model = payload.text_model
    org.byok_vision_model = payload.vision_model
    org.byok_stt_model = payload.stt_model
    await audit(session, org_id=org.id, actor_user_id=ctx.user.id, action="byok.save")
    await session.commit()
    return await public(session, org)


@router.post("/byok/test")
async def test_settings(
    ctx: Owner, session: DB, payload: ProviderSettings | dict[str, object] | None = None
) -> dict[str, bool]:
    org = ctx.org
    assert org is not None
    require_approved(org)
    if isinstance(payload, ProviderSettings):
        provider, key = payload.provider, payload.settings().credential(org)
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
    clear_routes(org)
    await audit(session, org_id=org.id, actor_user_id=ctx.user.id, action="byok.remove")
    await session.commit()
    return await public(session, org)


@router.delete("/byok")
async def remove_settings(ctx: Owner, session: DB) -> PublicSettings:
    assert ctx.org is not None
    org = await target(session, ctx.org.id, lock=True)
    require_approved(org)
    return await clear(org, ctx, session)


@router.get("/admin/organizations/{org_id}/byok")
async def inspect_settings(org_id: int, ctx: Admin, session: DB) -> PublicSettings:
    return await public(session, await target(session, org_id))


@router.delete("/admin/organizations/{org_id}/byok")
async def revoke_settings(org_id: int, ctx: Admin, session: DB) -> PublicSettings:
    return await clear(await target(session, org_id, lock=True), ctx, session)
