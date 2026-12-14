"""VK-адаптер (бот сообщества): long polling, события и доступные действия."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

from bots.common.actions import execute_actions
from bots.common.config import BotSettings, get_bot_settings
from bots.common.engine_client import EngineClient, EngineError

logger = logging.getLogger(__name__)
VK_API = "https://api.vk.com/method"
VK_API_VERSION = "5.199"


def extract_vk_urls(attachments: list[dict[str, Any]] | None) -> list[str]:
    urls: list[str] = []
    for attachment in attachments or []:
        link = attachment.get("link") if isinstance(attachment, dict) else None
        if isinstance(link, dict) and link.get("url"):
            urls.append(str(link["url"]))
        url = attachment.get("url") if isinstance(attachment, dict) else None
        if isinstance(url, str) and url.startswith(("http://", "https://")):
            urls.append(url)
    return urls


def vk_message_to_event(
    message: dict[str, Any], *, event_type: str = "message"
) -> dict[str, Any] | None:
    from_id = message.get("from_id")
    if from_id is None or int(from_id) < 0:
        return None
    peer_id = message.get("peer_id")
    if peer_id is None:
        return None
    text = str(message.get("text") or "")
    message_id = message.get("conversation_message_id") or message.get("id")
    return {
        "type": event_type,
        "platform": "vk",
        "chat": {"platform": "vk", "external_id": str(peer_id), "title": None},
        "user": {
            "id": str(from_id),
            "username": None,
            "name": None,
            "is_admin": False,
            "is_bot": False,
        },
        "message": {
            "id": str(message_id) if message_id is not None else None,
            "text": text,
            "urls": extract_vk_urls(message.get("attachments")),
            "reply_to_id": None,
            "is_forwarded": False,
            "forwarded_from": None,
        },
    }


class VkAdapter:
    """Исполняет действия движка через VK API; неподдерживаемые действия честно пропускает."""

    def __init__(self, token: str) -> None:
        self.token = token

    async def _api(self, method: str, params: dict[str, Any]) -> dict[str, Any] | None:
        payload = {**params, "access_token": self.token, "v": VK_API_VERSION}
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                response = await client.post(f"{VK_API}/{method}", data=payload)
                data = response.json()
            if "error" in data:
                logger.info("VK API %s: %s", method, data["error"].get("error_msg"))
                return None
            return data.get("response") if isinstance(data.get("response"), dict) else {"ok": True}
        except (httpx.HTTPError, ValueError) as exc:
            logger.info("VK API %s недоступен: %s", method, exc)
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
        result = await self._api(
            "messages.send",
            {"peer_id": str(chat_id), "message": text[:4000], "random_id": 0},
        )
        return result is not None

    async def delete_message(
        self, chat_id: Any, message_id: Any, params: dict[str, Any] | None = None
    ) -> bool:
        if not message_id:
            return False
        result = await self._api(
            "messages.delete",
            {"message_ids": str(message_id), "delete_for_everyone": 1},
        )
        return result is not None

    async def notify(self, chat_id: Any, text: str, params: dict[str, Any] | None = None) -> bool:
        return await self.reply(chat_id, text)

    async def kick(
        self, chat_id: Any, user_id: Any, text: str = "", params: dict[str, Any] | None = None
    ) -> bool:
        if not user_id:
            return False
        try:
            peer = int(chat_id)
        except (TypeError, ValueError):
            return False
        if peer < 2_000_000_000:
            return False
        chat_number = peer - 2_000_000_000
        result = await self._api(
            "messages.removeChatUser", {"chat_id": chat_number, "user_id": int(user_id)}
        )
        return result is not None

    async def ban(
        self,
        chat_id: Any,
        user_id: Any,
        delete_last_minutes: Any = None,
        text: str = "",
        params: dict[str, Any] | None = None,
    ) -> bool:
        return await self.kick(chat_id, user_id, text, params)


async def long_poll_one(
    config: dict[str, Any],
    client: EngineClient,
    executor: VkAdapter,
    client_http: httpx.AsyncClient,
) -> None:
    group_id = str(config["group_id"])
    token = str(config["token"])
    org_id = config.get("org_id")
    ensured: set[str] = set()
    while True:
        try:
            response = await client_http.get(
                f"{VK_API}/groups.getLongPollServer",
                params={"group_id": group_id, "access_token": token, "v": VK_API_VERSION},
            )
            data = response.json()
            server = data.get("response")
            if not server:
                logger.warning("VK long poll server не получен: %s", data.get("error"))
                await asyncio.sleep(5)
                continue
            key = server["key"]
            ts = server["ts"]
            while True:
                poll = await client_http.get(
                    server["server"],
                    params={"act": "a_check", "key": key, "ts": ts, "wait": 25},
                )
                poll_data = poll.json()
                if "failed" in poll_data:
                    if poll_data["failed"] == 1:
                        ts = poll_data.get("ts", ts)
                        continue
                    break
                ts = poll_data.get("ts", ts)
                for update in poll_data.get("updates", []):
                    update_type = update.get("type")
                    if update_type == "message_new":
                        event = vk_message_to_event(update.get("object", {}).get("message", {}))
                    elif update_type == "message_edit":
                        message = update.get("object", {})
                        message = (
                            message.get("message", message) if isinstance(message, dict) else {}
                        )
                        event = vk_message_to_event(message, event_type="edit")
                    else:
                        continue
                    if event is None:
                        continue
                    chat_id = event["chat"]["external_id"]
                    try:
                        if org_id and chat_id not in ensured:
                            await client.ensure_chat(
                                org_id=int(org_id), platform="vk", external_chat_id=chat_id
                            )
                            ensured.add(chat_id)
                        if org_id:
                            result = await client.send_event_for_org(event, int(org_id))
                        else:
                            result = await client.send_event(event)
                    except EngineError as exc:
                        logger.warning("VK событие не обработано: %s", exc)
                        continue
                    await execute_actions(result.get("actions") or [], executor, chat_id=chat_id)
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            logger.info("VK polling ошибка: %s", exc)
            await asyncio.sleep(5)


async def run_for_config(
    config: dict[str, Any], client: EngineClient, http_client: httpx.AsyncClient
) -> None:
    executor = VkAdapter(str(config["token"]))
    await long_poll_one(config, client, executor, http_client)


async def main_async() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    settings: BotSettings = get_bot_settings()
    client = EngineClient(settings.engine_base_url, settings.internal_token)
    configs: list[dict[str, Any]] = []
    try:
        data = await client.adapter_configs("vk")
        configs = list(data.get("items") or [])
    except EngineError as exc:
        logger.info("Конфигурация VK из движка недоступна: %s", exc)
    if not configs and settings.vk_group_token and settings.vk_group_id:
        configs = [
            {
                "org_id": None,
                "group_id": settings.vk_group_id,
                "token": settings.vk_group_token,
            }
        ]
    if not configs:
        if settings.bots_dry_run:
            logger.info("BOTS_DRY_RUN: VK-адаптер не настроен, запуск пропущен")
            return
        raise SystemExit(
            "Нет подключённого VK-сообщества: укажите токен в панели или VK_GROUP_TOKEN/VK_GROUP_ID"
        )
    async with httpx.AsyncClient(timeout=30.0) as http_client:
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
