"""Max Bot API: long polling, события и журнал исполнения действий."""

from __future__ import annotations

import asyncio
import logging
import math
from dataclasses import asdict
from typing import Any

import httpx

from bots.common.actions import ActionResult, execute_actions
from bots.common.config import get_bot_settings
from bots.common.engine_client import EngineClient, EngineError
from bots.common.intake import retry_engine_call

logger = logging.getLogger(__name__)
MAX_API_BASE = get_bot_settings().max_api_base_url


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _id(*values: Any) -> str | None:
    for value in values:
        if type(value) in (str, int) and str(value).strip():
            return str(value).strip()
    return None


def max_update_to_event(update: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(update, dict):
        return None
    kind = str(update.get("update_type") or update.get("type") or "message_created")
    event_type = {
        "message_created": "message",
        "message": "message",
        "message_edited": "edit",
        "message_edit": "edit",
        "edit": "edit",
        "message_callback": "callback",
        "bot_started": "join",
    }.get(kind)
    if not event_type:
        return None
    message = _mapping(update.get("message")) or _mapping(
        _mapping(update.get("object")).get("message")
    )
    callback = _mapping(update.get("callback"))
    sender = _mapping(message.get("sender"))
    if event_type == "callback":
        sender = _mapping(callback.get("user")) or _mapping(update.get("user")) or sender
    sender = sender or _mapping(update.get("user"))
    recipient = _mapping(message.get("recipient"))
    body = _mapping(message.get("body"))
    user_id = _id(sender.get("user_id"), sender.get("id"), update.get("user_id"))
    chat_id = _id(
        recipient.get("chat_id"),
        recipient.get("dialog_id"),
        recipient.get("user_id"),
        message.get("chat_id"),
        message.get("dialog_id"),
        update.get("chat_id"),
        update.get("dialog_id"),
        update.get("user_id"),
    )
    if not user_id or not chat_id or (not message and event_type in {"message", "edit"}):
        return None
    mid = _id(body.get("mid"), message.get("mid"), message.get("id"), update.get("message_id"))
    event: dict[str, Any] = {
        "type": event_type,
        "platform": "max",
        "bot_id": "max",
        "update_id": _id(update.get("update_id")),
        "chat": {
            "platform": "max",
            "external_id": chat_id,
            "title": recipient.get("title") or recipient.get("name"),
        },
        "user": {
            "id": user_id,
            "username": sender.get("username"),
            "name": sender.get("name") or sender.get("first_name"),
            "is_admin": False,
            "is_bot": bool(sender.get("is_bot", False)),
        },
    }
    if event_type == "callback":
        cid = _id(callback.get("callback_id"), update.get("callback_id"), update.get("id"))
        if not cid:
            return None
        event["update_id"] = event["update_id"] or cid
        event["callback"] = {
            "id": cid,
            "data": str(
                callback.get("payload") or update.get("payload") or callback.get("data") or ""
            ),
        }
        return event
    if not event["update_id"] and mid:
        if event_type == "edit":
            stamp = _id(update.get("timestamp"), message.get("timestamp"))
            event["update_id"] = f"edit:{mid}:{stamp}" if stamp else None
        else:
            event["update_id"] = mid
    text = str(body.get("text") or message.get("text") or "")
    caption = str(message.get("caption") or body.get("caption") or "")
    links = message.get("urls") or body.get("urls")
    urls = (
        [url for url in links if isinstance(url, str) and url.strip()]
        if isinstance(links, list)
        else []
    )
    attachments = []
    raw = body.get("attachments") or message.get("attachments")
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        payload = _mapping(item.get("payload")) or item
        attachments.append(
            {
                "kind": item.get("type") or "attachment",
                "file_name": payload.get("filename")
                or payload.get("file_name")
                or item.get("type")
                or "",
                "file_size": payload.get("size") or payload.get("file_size"),
                "mime_type": payload.get("mime_type") or payload.get("content_type") or "",
                "caption": caption,
            }
        )
    event["message"] = {
        "id": mid,
        "text": text,
        "caption": caption,
        "urls": urls,
        "has_link": bool(urls)
        or any(prefix in f"{text} {caption}".lower() for prefix in ("http://", "https://", "www.")),
        "attachments": attachments,
        "is_forwarded": bool(message.get("forwarded")),
        "forward_origin": "max:forward" if message.get("forwarded") else None,
        "sender_chat": _mapping(sender.get("chat")).get("title"),
    }
    return event


class MaxAdapter:
    def __init__(
        self,
        token: str,
        base_url: str | None = None,
        *,
        profile: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        settings = get_bot_settings()
        self.token = token.strip()
        self.base_url = (base_url or settings.max_api_base_url).strip().rstrip("/")
        name = (profile if profile is not None else settings.max_profile).strip().lower()
        self.profile = name if name in {"moderator", "notify"} else "readonly"
        self.dry_run = settings.bots_dry_run
        self.enabled = settings.max_enabled and bool(self.token)
        self.transport = transport

    async def _request(
        self, method: str, params: dict[str, str], body: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        if not self.enabled:
            return {"ok": False, "error_type": "not_configured"}
        if (
            self.dry_run
            or self.profile == "readonly"
            or (method == "DELETE" and self.profile != "moderator")
        ):
            return {
                "ok": False,
                "error_type": "unsupported",
                "detail": "Действие запрещено профилем Max",
            }
        try:
            async with httpx.AsyncClient(timeout=5, transport=self.transport) as http:
                response = await http.request(
                    method,
                    f"{self.base_url}/messages",
                    params=params,
                    json=body,
                    headers={"Authorization": self.token},
                    follow_redirects=False,
                )
        except httpx.TimeoutException:
            return {"ok": False, "error_type": "timeout"}
        except (httpx.HTTPError, httpx.InvalidURL, ValueError):
            return {"ok": False, "error_type": "unavailable"}
        if not response.is_success:
            result: dict[str, Any] = {
                "ok": False,
                "error_type": "http_error",
                "error_code": response.status_code,
            }
            try:
                retry = float(response.headers.get("Retry-After", ""))
                if math.isfinite(retry) and retry >= 0:
                    result["retry_after_seconds"] = retry
            except ValueError:
                pass
            return result
        try:
            data = response.json() if response.content else {}
        except ValueError:
            return {"ok": False, "error_type": "invalid_response"}
        if (
            not isinstance(data, dict)
            or data.get("ok") is False
            or data.get("success") in (False, "false")
            or data.get("error")
        ):
            return {"ok": False, "error_type": "api_error"}
        return {"ok": True}

    async def reply(
        self,
        chat_id: Any,
        text: str,
        reply_to_message_id: Any = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        target = _id(chat_id)
        if not target:
            return {"ok": False, "error_type": "invalid_target"}
        if not isinstance(text, str) or not text.strip():
            return {"ok": False, "error_type": "invalid_payload"}
        body: dict[str, Any] = {"text": text.strip()[:4000]}
        if mid := _id(reply_to_message_id):
            body["link"] = {"type": "reply", "mid": mid}
        return await self._request("POST", {"chat_id": target}, body)

    async def delete_message(
        self, chat_id: Any, message_id: Any, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        mid = _id(message_id, (params or {}).get("message_id"))
        if not mid:
            return {"ok": False, "error_type": "invalid_target"}
        return await self._request("DELETE", {"message_id": mid})

    async def notify(
        self, chat_id: Any, text: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        return await self.reply((params or {}).get("log_chat_id") or chat_id, text)

    async def warn(self, chat_id: Any, text: str) -> dict[str, Any]:
        return await self.reply(chat_id, text)


async def execute_and_report_actions(
    client: EngineClient,
    executor: MaxAdapter,
    response: dict[str, Any],
    *,
    chat_id: str,
    message_id: Any = None,
) -> list[ActionResult]:
    raw = response.get("actions")
    if executor.dry_run or response.get("dry_run") or not isinstance(raw, list):
        return []
    actions = [
        a
        for a in raw
        if isinstance(a, dict)
        and isinstance(a.get("type"), str)
        and 0 < len(a["type"]) <= 40
        and (a.get("params") is None or isinstance(a["params"], dict))
    ]
    results = await execute_actions(actions, executor, chat_id=chat_id)
    try:
        incident_id = (
            int(response["incident_id"]) if response.get("incident_id") is not None else None
        )
    except (ValueError, TypeError, OverflowError):
        incident_id = None
    verdict = {
        key: response.get(key)
        for key in (
            "verdict",
            "action",
            "score",
            "category",
            "categories",
            "layer",
            "explanation",
            "requires_manual_review",
        )
    }
    items = []
    for index, (action, result) in enumerate(zip(actions, results, strict=True)):
        if not result.ok and not result.error_type:
            result.error_type = "unsupported"
        items.append(
            {
                "platform": "max",
                "external_chat_id": chat_id,
                "incident_id": incident_id,
                "message_id": _id(
                    action.get("message_id"),
                    _mapping(action.get("params")).get("message_id"),
                    message_id,
                ),
                "action_type": result.action_type,
                "verdict": {**verdict, "source": "event", "incident_id": incident_id},
                "attempt": {
                    "type": result.action_type,
                    "payload": action,
                    "chat_id": chat_id,
                    "index": index,
                    "attempted": True,
                },
                "result": asdict(result),
            }
        )
    for offset in range(0, len(items), 50):
        try:
            await client.report_action_results(items[offset : offset + 50])
        except Exception:
            logger.warning("Не удалось отправить журнал действий Max")
    return results


async def _handle_event(
    event: dict[str, Any],
    org_id: int | None,
    ensured: set[str],
    client: EngineClient,
    executor: MaxAdapter,
) -> None:
    chat_id = event["chat"]["external_id"]
    if org_id is not None:
        if chat_id not in ensured:
            await retry_engine_call(
                lambda: client.ensure_chat(
                    org_id=org_id,
                    platform="max",
                    external_chat_id=chat_id,
                    title=event["chat"].get("title"),
                )
            )
            ensured.add(chat_id)
        result = await retry_engine_call(lambda: client.send_event_for_org(event, org_id))
    else:
        result = await retry_engine_call(lambda: client.send_event(event))
    if isinstance(result, dict):
        await execute_and_report_actions(
            client,
            executor,
            result,
            chat_id=chat_id,
            message_id=_mapping(event.get("message")).get("id"),
        )


async def long_poll_one(
    config: dict[str, Any],
    client: EngineClient,
    executor: MaxAdapter,
    http_client: httpx.AsyncClient,
) -> None:
    org_id = config.get("org_id")
    marker: int | None = None
    ensured: set[str] = set()
    while executor.enabled and not executor.dry_run:
        try:
            params = {"timeout": 25}
            if marker is not None:
                params["marker"] = marker
            response = await http_client.get(
                f"{executor.base_url}/updates",
                params=params,
                headers={"Authorization": executor.token},
                timeout=35.0,
                follow_redirects=False,
            )
            response.raise_for_status()
            data = _mapping(response.json())
            updates = data.get("updates")
            next_marker = data.get("marker", marker)
            if not isinstance(updates, list) or (
                next_marker is not None and type(next_marker) is not int
            ):
                raise ValueError("Invalid Max updates")
            for update in updates:
                event = max_update_to_event(update)
                if not event or event["user"]["is_bot"]:
                    continue
                try:
                    await _handle_event(event, org_id, ensured, client, executor)
                except EngineError as exc:
                    if exc.status_code is None or exc.status_code >= 500 or exc.status_code == 429:
                        raise
                    logger.warning("Max событие отклонено: статус %s", exc.status_code)
            marker = next_marker
        except (
            httpx.HTTPError,
            httpx.InvalidURL,
            EngineError,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
        ) as exc:
            logger.warning("Max polling: %s", type(exc).__name__)
            await asyncio.sleep(5)


async def run_for_config(
    config: dict[str, Any], client: EngineClient, http_client: httpx.AsyncClient
) -> None:
    await long_poll_one(config, client, MaxAdapter(config["token"]), http_client)


async def main_async() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    settings = get_bot_settings()
    if not settings.max_enabled or settings.bots_dry_run:
        logger.info("Max polling отключён")
        return
    client = EngineClient(settings.engine_base_url, settings.internal_token)
    try:
        try:
            items = _mapping(await client.adapter_configs("max")).get("items")
        except (EngineError, ValueError):
            logger.warning("Конфигурация Max из движка недоступна")
            items = []
        configs = []
        for item in items if isinstance(items, list) else []:
            token = _mapping(item).get("token")
            org_id = _mapping(item).get("org_id")
            if isinstance(token, str) and token.strip() and type(org_id) is int and org_id > 0:
                configs.append({"token": token.strip(), "org_id": org_id})
        if not configs and settings.max_bot_token:
            configs.append({"org_id": None, "token": settings.max_bot_token})
        if not configs:
            raise SystemExit("Нет подключённого Max-бота: укажите токен в панели или MAX_BOT_TOKEN")
        async with httpx.AsyncClient(timeout=40.0) as http_client, asyncio.TaskGroup() as tasks:
            for config in configs:
                tasks.create_task(run_for_config(config, client, http_client))
    finally:
        await client.close()


def main() -> None:
    asyncio.run(main_async())


if __name__ == "__main__":
    main()
