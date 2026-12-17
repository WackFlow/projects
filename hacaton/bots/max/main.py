"""Max-адаптер (Max Bot API через httpx): long polling, события и доступные действия."""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

import httpx

from bots.common.actions import execute_actions
from bots.common.config import BotSettings, get_bot_settings
from bots.common.engine_client import EngineClient, EngineError

logger = logging.getLogger(__name__)
MAX_API_BASE = os.getenv("MAX_API_BASE", "https://botapi.max.ru").rstrip("/")


def max_update_to_event(update: dict[str, Any]) -> dict[str, Any] | None:
    update_type = update.get("update_type") or update.get("type")
    message = update.get("message")
    if message is None and isinstance(update.get("object"), dict):
        message = update.get("object", {}).get("message")
    if not isinstance(message, dict):
        return None
    known_types = {
        None,
        "message_created",
        "message_edited",
        "message_callback",
        "bot_started",
    }
    if update_type not in known_types and "message" not in update:
        return None
    sender = message.get("sender") or {}
    recipient = message.get("recipient") or {}
    body = message.get("body") or {}
    user_id = sender.get("user_id") or (update.get("user") or {}).get("user_id")
    chat_id = recipient.get("chat_id") or update.get("chat_id") or user_id
    if user_id is None or chat_id is None:
        return None
    mid = body.get("mid") or message.get("id") or update.get("message_id")
    text = body.get("text") or message.get("text") or ""
    event_type = "edit" if update_type == "message_edited" else "message"
    return {
        "type": event_type,
        "platform": "max",
        "chat": {
            "platform": "max",
            "external_id": str(chat_id),
            "title": recipient.get("title") or recipient.get("name"),
        },
        "user": {
            "id": str(user_id),
            "username": sender.get("username"),
            "name": sender.get("name"),
            "is_admin": False,
            "is_bot": bool(sender.get("is_bot", False)),
        },
        "message": {
            "id": str(mid) if mid is not None else None,
            "text": str(text),
            "urls": [],
            "reply_to_id": None,
            "is_forwarded": False,
            "forwarded_from": None,
        },
    }


class MaxAdapter:
    """Исполняет поддерживаемые действия через Max Bot API."""

    def __init__(self, token: str, base_url: str = MAX_API_BASE) -> None:
        self.token = token
        self.base_url = base_url.rstrip("/")

    def _headers(self) -> dict[str, str]:
        return {"Authorization": self.token}

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                response = await client.request(
                    method,
                    f"{self.base_url}{path}",
                    params=params,
                    json=json,
                    headers=self._headers(),
                )
            if response.status_code >= 400:
                logger.info("Max API %s %s: %s", method, path, response.text[:200])
                return None
            data = response.json() if response.content else {}
            return data if isinstance(data, dict) else {"ok": True}
        except (httpx.HTTPError, ValueError) as exc:
            logger.info("Max API недоступен: %s", exc)
            return None

    async def reply(
        self,
        chat_id: Any,
        text: str,
        reply_to_message_id: Any = None,
        params: dict[str, Any] | None = None,
    ) -> bool:
        if not text:
            return False
        body: dict[str, Any] = {"text": text[:4000]}
        if reply_to_message_id:
            body["link"] = {"type": "reply", "mid": str(reply_to_message_id)}
        result = await self._request("POST", "/messages", params={"chat_id": chat_id}, json=body)
        return result is not None

    async def delete_message(
        self, chat_id: Any, message_id: Any, params: dict[str, Any] | None = None
    ) -> bool:
        if not message_id:
            return False
        result = await self._request("DELETE", "/messages", params={"message_id": message_id})
        return result is not None

    async def notify(self, chat_id: Any, text: str, params: dict[str, Any] | None = None) -> bool:
        return await self.reply(chat_id, text)


async def long_poll_one(
    config: dict[str, Any],
    client: EngineClient,
    executor: MaxAdapter,
    http_client: httpx.AsyncClient,
) -> None:
    org_id = config.get("org_id")
    token = str(config["token"])
    headers = {"Authorization": token}
    marker: int | None = None
    ensured: set[str] = set()
    while True:
        try:
            params: dict[str, Any] = {"timeout": 25}
            if marker is not None:
                params["marker"] = marker
            response = await http_client.get(
                f"{MAX_API_BASE}/updates", params=params, headers=headers, timeout=35.0
            )
            if response.status_code >= 400:
                logger.warning("Max updates HTTP %s: %s", response.status_code, response.text[:200])
                await asyncio.sleep(5)
                continue
            data = response.json()
            marker = data.get("marker", marker)
            for update in data.get("updates") or []:
                event = max_update_to_event(update)
                if event is None:
                    continue
                chat_id = event["chat"]["external_id"]
                try:
                    if org_id and chat_id not in ensured:
                        await client.ensure_chat(
                            org_id=int(org_id),
                            platform="max",
                            external_chat_id=chat_id,
                            title=event["chat"].get("title"),
                        )
                        ensured.add(chat_id)
                    if org_id:
                        result = await client.send_event_for_org(event, int(org_id))
                    else:
                        result = await client.send_event(event)
                except EngineError as exc:
                    logger.warning("Max событие не обработано: %s", exc)
                    continue
                if not result.get("dry_run"):
                    await execute_actions(result.get("actions") or [], executor, chat_id=chat_id)
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            logger.info("Max polling ошибка: %s", exc)
            await asyncio.sleep(5)


async def run_for_config(
    config: dict[str, Any], client: EngineClient, http_client: httpx.AsyncClient
) -> None:
    executor = MaxAdapter(str(config["token"]))
    await long_poll_one(config, client, executor, http_client)


async def main_async() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    settings: BotSettings = get_bot_settings()
    client = EngineClient(settings.engine_base_url, settings.internal_token)
    configs: list[dict[str, Any]] = []
    try:
        data = await client.adapter_configs("max")
        configs = list(data.get("items") or [])
    except EngineError as exc:
        logger.info("Конфигурация Max из движка недоступна: %s", exc)
    if not configs and settings.max_bot_token:
        configs = [{"org_id": None, "token": settings.max_bot_token}]
    if not configs:
        if settings.bots_dry_run:
            logger.info("BOTS_DRY_RUN: Max-адаптер не настроен, запуск пропущен")
            return
        raise SystemExit("Нет подключённого Max-бота: укажите токен в панели или MAX_BOT_TOKEN")
    async with httpx.AsyncClient(timeout=40.0) as http_client:
        tasks = [
            asyncio.create_task(run_for_config(config, client, http_client)) for config in configs
        ]
        try:
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
    await client.close()


def main() -> None:
    asyncio.run(main_async())


if __name__ == "__main__":
    main()
