"""Идемпотентное наполнение демо-стенда: организация, чаты, правила, dry-run, инциденты."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import selectinload

ENGINE_ROOT = Path(__file__).resolve().parents[1]
if str(ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(ENGINE_ROOT))

from app.core.security import hash_password
from app.db import normalize_db_url
from app.models.entities import (
    Chat,
    ChatSettings,
    Incident,
    Membership,
    Organization,
    PolicyVersion,
    User,
)
from app.services.policy_service import create_initial_policy_version
from app.services.stats import bump_daily_stat

DEFAULT_ORG_NAME = "Демо EasyContur"
DEFAULT_ORG_SLUG = "demo-easycontur"
DEFAULT_OWNER_EMAIL = "demo-seed@easycontur.local"
DEFAULT_RULES = "демо-спам\nзапрещённый промокод\n"


def _chats() -> list[dict[str, Any]]:
    return [
        {
            "platform": "telegram",
            "external_id": "-1009000001",
            "title": "Демо: поддержка сообщества",
            "rules": DEFAULT_RULES,
            "stop_words": ["демо-спам", "запрещённый промокод"],
            "review_threshold": 40,
            "block_threshold": 70,
            "shadow_mode": True,
        },
        {
            "platform": "telegram",
            "external_id": "-1009000002",
            "title": "Демо: чат объявлений",
            "rules": "куплю аккаунт\nгарантированный доход\n",
            "stop_words": ["гарантированный доход"],
            "review_threshold": 35,
            "block_threshold": 65,
            "shadow_mode": True,
        },
        {
            "platform": "vk",
            "external_id": "-9000001",
            "title": "Демо: VK беседа",
            "rules": "демо-спам\n",
            "stop_words": ["демо-спам"],
            "review_threshold": 40,
            "block_threshold": 70,
            "shadow_mode": False,
        },
    ]


def _incident_templates(chat_external_id: str) -> list[dict[str, Any]]:
    now = datetime.now(UTC)
    return [
        {
            "chat_external_id": chat_external_id,
            "message_id": "seed:demo:phishing-1",
            "message_revision": "seedrev-phishing-1",
            "platform_user_id": "700001",
            "username": "demo_spamer",
            "text": (
                "Срочно! Ваш аккаунт Госуслуг заблокирован, подтвердите данные на gosuslugi-pay.ru"
            ),
            "verdict": "block",
            "action_taken": "delete",
            "category": "PHISHING",
            "categories": ["PHISHING"],
            "score": 96,
            "status": "auto",
            "simhash": "a1b2c3d4e5f60718",
            "cluster_id": "seed-campaign-phishing",
            "trace": {"decision": {"reason_code": "phishing.gosuslugi_fake"}},
            "findings": [
                {
                    "rule_id": "phishing.gosuslugi_fake",
                    "title": "Фишинговая ссылка",
                    "category": "PHISHING",
                    "score": 96,
                }
            ],
            "created_at": now,
        },
        {
            "chat_external_id": chat_external_id,
            "message_id": "seed:demo:phishing-2",
            "message_revision": "seedrev-phishing-2",
            "platform_user_id": "700002",
            "username": "demo_spamer_2",
            "text": (
                "Ваш аккаунт Госуслуг будет удалён! Срочно подтвердите: "
                "https://gosuslugi-pay.ru/login"
            ),
            "verdict": "block",
            "action_taken": "delete",
            "category": "PHISHING",
            "categories": ["PHISHING"],
            "score": 95,
            "status": "auto",
            "simhash": "a1b2c3d4e5f60718",
            "cluster_id": "seed-campaign-phishing",
            "trace": {"decision": {"reason_code": "phishing.gosuslugi_fake"}},
            "findings": [
                {
                    "rule_id": "phishing.gosuslugi_fake",
                    "title": "Фишинговая ссылка",
                    "category": "PHISHING",
                    "score": 95,
                }
            ],
            "created_at": now,
        },
        {
            "chat_external_id": chat_external_id,
            "message_id": "seed:demo:scam-1",
            "message_revision": "seedrev-scam-1",
            "platform_user_id": "700003",
            "username": "demo_scammer",
            "text": "Гарантированный доход 300% в день, переведи деньги на карту 2202 **** 0000",
            "verdict": "review",
            "action_taken": "queued_review",
            "category": "SCAM",
            "categories": ["SCAM"],
            "score": 64,
            "status": "review",
            "simhash": "b1b2c3d4e5f60718",
            "cluster_id": "seed-campaign-scam",
            "trace": {"decision": {"reason_code": "scam.guaranteed_income"}},
            "findings": [
                {
                    "rule_id": "scam.guaranteed_income",
                    "title": "Обещание гарантированного дохода",
                    "category": "SCAM",
                    "score": 64,
                }
            ],
            "created_at": now,
        },
        {
            "chat_external_id": chat_external_id,
            "message_id": "seed:demo:spam-1",
            "message_revision": "seedrev-spam-1",
            "platform_user_id": "700004",
            "username": "demo_promo",
            "text": "Демо-спам: купите базы данных пользователей, пишите в личку",
            "verdict": "block",
            "action_taken": "warn",
            "category": "SPAM",
            "categories": ["SPAM"],
            "score": 88,
            "status": "auto",
            "simhash": "c1b2c3d4e5f60718",
            "cluster_id": "seed-campaign-spam",
            "trace": {"decision": {"reason_code": "rules.custom"}},
            "findings": [
                {
                    "rule_id": "rules.custom",
                    "title": "Пользовательское правило: демо-спам",
                    "category": "SPAM",
                    "score": 88,
                }
            ],
            "created_at": now,
        },
        {
            "chat_external_id": chat_external_id,
            "message_id": "seed:demo:recruitment-1",
            "message_revision": "seedrev-recruitment-1",
            "platform_user_id": "700005",
            "username": "demo_hr",
            "text": "Набираю людей в схему быстрого заработка без опыта, вложения 5000 руб.",
            "verdict": "review",
            "action_taken": "queued_review",
            "category": "RECRUITMENT",
            "categories": ["RECRUITMENT"],
            "score": 58,
            "status": "review",
            "simhash": "d1b2c3d4e5f60718",
            "cluster_id": None,
            "trace": {"decision": {"reason_code": "recruitment.investment"}},
            "findings": [
                {
                    "rule_id": "recruitment.investment",
                    "title": "Вовлечение в сомнительный заработок",
                    "category": "RECRUITMENT",
                    "score": 58,
                }
            ],
            "created_at": now,
        },
    ]


async def seed_demo(
    session: AsyncSession,
    *,
    org_name: str = DEFAULT_ORG_NAME,
    slug: str = DEFAULT_ORG_SLUG,
    owner_email: str = DEFAULT_OWNER_EMAIL,
    password: str | None = None,
) -> dict[str, Any]:
    created: dict[str, int] = {
        "org": 0,
        "user": 0,
        "membership": 0,
        "chats": 0,
        "policy_versions": 0,
        "incidents": 0,
    }
    org = (
        await session.execute(select(Organization).where(Organization.slug == slug))
    ).scalar_one_or_none()
    if org is None:
        org = Organization(
            name=org_name,
            slug=slug,
            status="approved",
            plan="pro",
            max_chats=100,
            max_events_per_minute=6000,
            max_webhooks=50,
            shadow_mode=True,
        )
        session.add(org)
        await session.flush()
        created["org"] = 1
    else:
        org.name = org_name
        org.status = "approved"
        org.shadow_mode = True
        if org.deleted_at is not None:
            org.deleted_at = None

    email = owner_email.strip().lower()
    owner = (await session.execute(select(User).where(User.email == email))).scalar_one_or_none()
    if owner is None:
        owner = User(
            email=email,
            name="Демо-владелец",
            password_hash=hash_password(password) if password else None,
        )
        session.add(owner)
        await session.flush()
        created["user"] = 1
    elif password and not owner.password_hash:
        owner.password_hash = hash_password(password)
    if org.owner_user_id is None:
        org.owner_user_id = owner.id
    if owner.active_org_id is None:
        owner.active_org_id = org.id
    membership = (
        await session.execute(
            select(Membership).where(Membership.org_id == org.id, Membership.user_id == owner.id)
        )
    ).scalar_one_or_none()
    if membership is None:
        session.add(Membership(org_id=org.id, user_id=owner.id, role="owner"))
        await session.flush()
        created["membership"] = 1
    elif membership.role != "owner":
        membership.role = "owner"

    chats: list[Chat] = []
    for spec in _chats():
        chat = (
            await session.execute(
                select(Chat)
                .options(selectinload(Chat.settings))
                .where(
                    Chat.platform == spec["platform"],
                    Chat.external_id == spec["external_id"],
                )
            )
        ).scalar_one_or_none()
        if chat is None:
            chat = Chat(
                org_id=org.id,
                platform=spec["platform"],
                external_id=spec["external_id"],
                title=spec["title"],
                mode="auto",
                shadow_mode=bool(spec["shadow_mode"]),
                policy_version=1,
            )
            session.add(chat)
            await session.flush()
            settings = ChatSettings(
                chat_id=chat.id,
                review_threshold=int(spec["review_threshold"]),
                block_threshold=int(spec["block_threshold"]),
                custom_rules_text=str(spec["rules"]),
                rules_text=str(spec["rules"]),
                stop_words=list(spec["stop_words"]),
                enabled_categories=["PHISHING", "RECRUITMENT", "SCAM", "SPAM", "TOXICITY", "RULES"],
                antiraid={
                    "enabled": True,
                    "messages_per_10s": 12,
                    "joins_per_minute": 12,
                    "duplicate_threshold": 3,
                    "action": "restrict",
                },
            )
            chat.settings = settings
            session.add(settings)
            await session.flush()
            created["chats"] += 1
        else:
            chat.org_id = org.id
            chat.title = spec["title"]
            chat.shadow_mode = bool(spec["shadow_mode"])
            settings = chat.settings
            if settings is None:
                settings = await session.get(ChatSettings, chat.id)
                if settings is None:
                    settings = ChatSettings(chat_id=chat.id)
                    session.add(settings)
                chat.settings = settings
            if not settings.custom_rules_text:
                settings.custom_rules_text = str(spec["rules"])
            if not settings.rules_text:
                settings.rules_text = str(spec["rules"])
            if not settings.stop_words:
                settings.stop_words = list(spec["stop_words"])
        existing_policy = await session.scalar(
            select(PolicyVersion.id).where(PolicyVersion.chat_id == chat.id).limit(1)
        )
        if existing_policy is None:
            if not chat.policy_version:
                chat.policy_version = 1
            await create_initial_policy_version(session, chat, settings)
            created["policy_versions"] += 1
        elif chat.policy_version is None:
            chat.policy_version = 1
        chats.append(chat)

    incidents_created = 0
    for chat, spec in zip(chats, _chats(), strict=False):
        for template in _incident_templates(str(spec["external_id"])):
            existing = (
                await session.execute(
                    select(Incident.id).where(
                        Incident.chat_id == chat.id,
                        Incident.platform == chat.platform,
                        Incident.message_id == template["message_id"],
                        Incident.message_revision == template["message_revision"],
                    )
                )
            ).scalar_one_or_none()
            if existing is not None:
                continue
            created_at = template.get("created_at") or datetime.now(UTC)
            incident = Incident(
                org_id=org.id,
                chat_id=chat.id,
                platform=chat.platform,
                external_chat_id=chat.external_id,
                message_id=template["message_id"],
                message_revision=template["message_revision"],
                platform_user_id=template["platform_user_id"],
                username=template["username"],
                text=str(template["text"]),
                verdict=template["verdict"],
                action_taken=template["action_taken"],
                category=template["category"],
                categories=list(template["categories"]),
                score=int(template["score"]),
                findings=list(template["findings"]),
                trace=dict(template["trace"]),
                actions=[],
                source="seed",
                status=template["status"],
                dry_run=True,
                simhash=template.get("simhash"),
                cluster_id=template.get("cluster_id"),
                meta_json={"seed": True, "chat_external_id": chat.external_id},
                expires_at=datetime.now(UTC).replace(microsecond=0) + timedelta(days=30),
                created_at=created_at,
            )
            session.add(incident)
            await session.flush()
            await bump_daily_stat(
                session,
                chat=chat,
                incidents=1,
                category=str(template["category"]),
                clusters=1 if template.get("cluster_id") else 0,
            )
            incidents_created += 1
    created["incidents"] = incidents_created
    await session.flush()
    returned_chat = await session.scalar(
        select(Chat).where(Chat.org_id == org.id).order_by(Chat.id.asc()).limit(1)
    )
    latest_policy = (
        await session.scalar(
            select(PolicyVersion)
            .where(PolicyVersion.chat_id == returned_chat.id)
            .order_by(PolicyVersion.version.desc())
            .limit(1)
        )
        if returned_chat is not None
        else None
    )
    return {
        "org_id": org.id,
        "slug": org.slug,
        "owner_user_id": owner.id,
        "owner_email": owner.email,
        "created": created,
        "total_chats": len(chats),
        "total_incidents": int(
            await session.scalar(
                select(func.count()).select_from(Incident).where(Incident.org_id == org.id)
            )
            or 0
        ),
        "sample_policy_version": latest_policy.version if latest_policy else None,
    }


async def _main(args: argparse.Namespace) -> dict[str, Any]:
    database_url = args.database_url or os.getenv("DATABASE_URL", "")
    if not database_url:
        raise SystemExit("Укажите --database-url или DATABASE_URL")
    engine = create_async_engine(normalize_db_url(database_url), pool_pre_ping=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as session:
            try:
                await session.execute(text("SELECT 1 FROM organizations LIMIT 1"))
            except Exception as exc:
                raise SystemExit(
                    "Схема БД не готова: выполните alembic upgrade head перед seed_demo.py"
                ) from exc
            await session.rollback()
            result = await seed_demo(
                session,
                org_name=args.org_name,
                slug=args.slug,
                owner_email=args.owner_email,
                password=args.password,
            )
            await session.commit()
            return result
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", default="")
    parser.add_argument("--org-name", default=DEFAULT_ORG_NAME)
    parser.add_argument("--slug", default=DEFAULT_ORG_SLUG)
    parser.add_argument("--owner-email", default=DEFAULT_OWNER_EMAIL)
    parser.add_argument("--password", default=os.getenv("DEMO_SEED_PASSWORD") or None)
    args = parser.parse_args()
    result = asyncio.run(_main(args))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
