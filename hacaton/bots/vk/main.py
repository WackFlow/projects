"""VK-адаптер (бот сообщества): события, Callback-контур, long polling и действия."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any
from urllib.parse import urlsplit

import httpx

from bots.common.actions import ActionResult, execute_actions
from bots.common.config import BotSettings, get_bot_settings, parse_vk_groups
from bots.common.engine_client import EngineClient, EngineError, process_action_queue
from bots.common.intake import (
    attach_delivery_ids,
    is_retryable_engine_error,
    retry_engine_call,
)
from bots.common.logging_config import (
    configure_json_logging,
    current_request_id,
    new_request_id,
    reset_request_id,
    set_request_id,
)

logger = logging.getLogger(__name__)
VK_API = "https://api.vk.com/method"
VK_API_VERSION = "5.199"
VK_LONG_POLL_HOSTS = frozenset({"lp.vk.com", "im.vk.com", "vk.com"})
VK_REQUEST_TIMEOUT = 10.0
VK_LONG_POLL_TIMEOUT = 40.0
VK_RECONNECT_BASE_SECONDS = 2.0
VK_RECONNECT_MAX_SECONDS = 60.0


def reconnect_delay(attempt: int, *, base: float = VK_RECONNECT_BASE_SECONDS) -> float:
    return min(VK_RECONNECT_MAX_SECONDS, max(0.1, float(base)) * (2 ** max(0, int(attempt))))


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
            "is_forwarded": bool(message.get("fwd_messages") or message.get("is_forwarded")),
            "forwarded_from": None,
        },
    }


def _delete_event(update_object: dict[str, Any], group_id: str | None) -> dict[str, Any] | None:
    message = (
        update_object["message"]
        if isinstance(update_object.get("message"), dict)
        else update_object
    )
    peer_id = message.get("peer_id") or update_object.get("peer_id") or group_id
    message_id = message.get("conversation_message_id") or message.get("id")
    if message_id is None:
        message_ids = update_object.get("message_ids") or message.get("message_ids")
        if isinstance(message_ids, list) and message_ids:
            message_id = message_ids[0]
    if message_id is None or peer_id is None:
        return None
    from_id = message.get("from_id") or update_object.get("from_id")
    user: dict[str, Any] | None = None
    if from_id is not None:
        try:
            if int(from_id) > 0:
                user = {
                    "id": str(from_id),
                    "username": None,
                    "name": None,
                    "is_admin": False,
                    "is_bot": False,
                }
        except (TypeError, ValueError):
            user = None
    return {
        "type": "delete",
        "platform": "vk",
        "chat": {"platform": "vk", "external_id": str(peer_id), "title": None},
        "user": user,
        "message": {"id": str(message_id), "text": ""},
    }


def vk_delivery_ids(
    update: dict[str, Any], effective_group: str | int | None
) -> tuple[str | None, str | None]:
    """Стабильные bot_id/update_id VK: community id и event_id, строки для callback/polling."""
    bot_id = str(effective_group) if effective_group is not None else None
    raw_update_id = update.get("event_id")
    if raw_update_id is None:
        raw_update_id = update.get("update_id")
    update_id = str(raw_update_id) if raw_update_id is not None else None
    return bot_id, update_id


def vk_update_to_event(
    update: dict[str, Any], *, group_id: str | int | None = None
) -> dict[str, Any] | None:
    if not isinstance(update, dict):
        return None
    update_type = str(update.get("type") or "")
    raw_object = update.get("object")
    obj: dict[str, Any] = raw_object if isinstance(raw_object, dict) else {}
    effective_group = update.get("group_id") or group_id
    bot_id, update_id = vk_delivery_ids(update, effective_group)
    event: dict[str, Any] | None = None
    if update_type == "message_new":
        message = obj["message"] if isinstance(obj.get("message"), dict) else obj
        event = vk_message_to_event(message)
    elif update_type == "message_edit":
        message = obj["message"] if isinstance(obj.get("message"), dict) else obj
        event = vk_message_to_event(message, event_type="edit")
    elif update_type in {"message_delete", "message_deny"}:
        event = _delete_event(obj, str(effective_group) if effective_group is not None else None)
    elif update_type in {"group_join", "group_leave"}:
        user_id = obj.get("user_id")
        if user_id is not None and effective_group is not None:
            chat = {"platform": "vk", "external_id": str(effective_group), "title": None}
            event = {
                "type": "join" if update_type == "group_join" else "leave",
                "platform": "vk",
                "chat": chat,
                "user": {
                    "id": str(user_id),
                    "username": None,
                    "name": None,
                    "is_admin": False,
                    "is_bot": False,
                },
            }
            link = obj.get("link")
            if update_type == "group_join" and isinstance(link, str) and link:
                event["invite_link"] = link
    elif update_type in {
        "group_join_request",
        "group_candidate_join",
        "group_candidate_join_request",
        "group_join_request_new",
    }:
        user_id = obj.get("user_id")
        if user_id is None and isinstance(obj.get("candidate"), dict):
            user_id = obj["candidate"].get("user_id")
        if user_id is not None and effective_group is not None:
            event = {
                "type": "chat_join_request",
                "platform": "vk",
                "chat": {"platform": "vk", "external_id": str(effective_group), "title": None},
                "user": {
                    "id": str(user_id),
                    "username": None,
                    "name": None,
                    "is_admin": False,
                    "is_bot": False,
                },
            }
    return attach_delivery_ids(event, bot_id=bot_id, update_id=update_id)


def is_allowed_vk_long_poll_url(url: str) -> bool:
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    if parsed.scheme != "https" or parsed.username or parsed.password:
        return False
    host = (parsed.hostname or "").lower()
    return host in VK_LONG_POLL_HOSTS or host.endswith(".vk.com")


class VkAdapter:
    """Исполняет действия движка через VK API; неподдерживаемые действия честно пропускает."""

    def __init__(
        self,
        token: str,
        *,
        timeout: float = VK_REQUEST_TIMEOUT,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.token = token
        self.timeout = timeout
        self._transport = transport

    async def _api(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        payload = {**params, "access_token": self.token, "v": VK_API_VERSION}
        url = f"{VK_API}/{method}"
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(self.timeout),
                transport=self._transport,
                follow_redirects=False,
            ) as client:
                response = await client.post(url, data=payload)
                response.raise_for_status()
                data = response.json()
        except httpx.TimeoutException:
            logger.info("VK API %s: таймаут", method)
            return {"ok": False, "detail": "VK API: таймаут", "error_type": "timeout"}
        except (httpx.HTTPError, ValueError):
            logger.info("VK API %s недоступен", method)
            return {"ok": False, "detail": "VK API недоступен", "error_type": "unavailable"}
        if not isinstance(data, dict):
            return {
                "ok": False,
                "detail": "VK API: некорректный ответ",
                "error_type": "invalid_response",
            }
        if "error" in data:
            error = data.get("error")
            code = error.get("error_code") if isinstance(error, dict) else None
            logger.info("VK API %s: ошибка code=%s", method, code)
            try:
                error_code = int(code) if code is not None else None
            except (TypeError, ValueError):
                error_code = None
            return {
                "ok": False,
                "detail": "VK API отклонил действие",
                "error_type": "vk_api_error",
                "error_code": error_code,
            }
        result = data.get("response")
        if method == "messages.delete" and isinstance(result, dict):
            result = result.get(str(params["message_ids"]))
        if type(result) is not int or result <= 0:
            return {"ok": False, "detail": "VK не подтвердил действие", "error_type": "unconfirmed"}
        return {"ok": True}

    async def reply(
        self,
        chat_id: Any,
        text: str,
        reply_to_message_id: Any = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not text:
            return {"ok": False, "detail": "пустой текст"}
        peer = str(chat_id or "").strip()
        if not peer.lstrip("-").isdigit():
            return {"ok": False, "detail": "некорректный peer_id", "error_type": "invalid_target"}
        return await self._api(
            "messages.send",
            {"peer_id": peer, "message": text[:4000], "random_id": 0},
        )

    async def delete_message(
        self, chat_id: Any, message_id: Any, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        if not message_id:
            return {"ok": False, "detail": "не указан message_id"}
        payload: dict[str, Any] = {
            "message_ids": str(message_id),
            "delete_for_everyone": 1,
        }
        peer = str(chat_id or "").strip()
        if peer.lstrip("-").isdigit():
            payload["peer_id"] = peer
        return await self._api("messages.delete", payload)

    async def notify(
        self, chat_id: Any, text: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        return await self.reply(chat_id, text)

    async def kick(
        self, chat_id: Any, user_id: Any, text: str = "", params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        if not user_id:
            return {"ok": False, "detail": "не указан user_id"}
        try:
            peer = int(chat_id)
            target_user = int(user_id)
        except (TypeError, ValueError):
            return {"ok": False, "detail": "некорректный идентификатор"}
        if peer < 2_000_000_000:
            return {
                "ok": False,
                "detail": "VK: исключение доступно только в беседах",
                "error_type": "unsupported",
            }
        chat_number = peer - 2_000_000_000
        return await self._api(
            "messages.removeChatUser", {"chat_id": chat_number, "user_id": target_user}
        )

    async def ban(
        self,
        chat_id: Any,
        user_id: Any,
        delete_last_minutes: Any = None,
        text: str = "",
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return await self.kick(chat_id, user_id, text, params)


def _action_to_dict(action: Any) -> dict[str, Any]:
    if isinstance(action, dict):
        return dict(action)
    model_dump: Callable[[], Mapping[str, object]] | None = getattr(action, "model_dump", None)
    if callable(model_dump):
        return dict(model_dump())
    return dict(action)


def _journal_items(
    *,
    chat_id: Any,
    incident_id: int | None,
    message_id: Any,
    actions: list[dict[str, Any]],
    results: list[ActionResult],
    verdict: dict[str, Any],
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for index, action in enumerate(actions):
        action_dict = _action_to_dict(action)
        action_type = str(action_dict.get("type", ""))
        result = (
            results[index]
            if index < len(results)
            else ActionResult(action_type, False, "результат не получен")
        )
        target = action_dict.get("message_id") or message_id
        items.append(
            {
                "platform": "vk",
                "external_chat_id": str(chat_id),
                "incident_id": incident_id,
                "message_id": str(target) if target is not None else None,
                "action_type": action_type,
                "verdict": dict(verdict),
                "attempt": {
                    "type": action_type,
                    "payload": action_dict,
                    "chat_id": str(chat_id),
                    "index": index,
                    "attempted": True,
                },
                "result": {
                    "ok": bool(result.ok),
                    "detail": result.detail,
                    "error_type": result.error_type,
                    "error_code": result.error_code,
                },
            }
        )
    return items


def _verdict_from_response(response: dict[str, Any], incident_id: int | None) -> dict[str, Any]:
    return {
        "source": "event",
        "verdict": response.get("verdict"),
        "action": response.get("action"),
        "score": response.get("score"),
        "category": response.get("category"),
        "categories": list(response.get("categories") or []),
        "layer": response.get("layer"),
        "explanation": response.get("explanation"),
        "incident_id": incident_id,
        "requires_manual_review": bool(response.get("requires_manual_review", False)),
    }


async def execute_and_report_actions(
    client: Any,
    executor: Any,
    response: dict[str, Any],
    *,
    chat_id: str,
    message_id: Any = None,
) -> list[ActionResult]:
    raw_actions = response.get("actions") or []
    if response.get("dry_run") or not raw_actions:
        return []
    actions = [_action_to_dict(action) for action in raw_actions]
    results = await execute_actions(actions, executor, chat_id=chat_id)
    incident_id = response.get("incident_id")
    try:
        incident_value = int(incident_id) if incident_id is not None else None
    except (TypeError, ValueError):
        incident_value = None
    items = _journal_items(
        chat_id=chat_id,
        incident_id=incident_value,
        message_id=message_id,
        actions=actions,
        results=results,
        verdict=_verdict_from_response(response, incident_value),
    )
    report: Callable[[list[dict[str, Any]]], Awaitable[object]] | None = getattr(
        client, "report_action_results", None
    )
    if callable(report):
        try:
            await report(items)
        except EngineError as exc:
            logger.warning("Не удалось отправить журнал действий VK: %s", exc)
        except Exception as exc:
            logger.warning("Ошибка отправки журнала действий VK: %s", exc)
    return results


async def dispatch_update(
    update: dict[str, Any],
    *,
    group_id: str | int | None,
    org_id: int | None,
    client: Any,
    executor: Any,
    ensured: set[str] | None = None,
) -> dict[str, Any] | None:
    existing = current_request_id()
    started = time.perf_counter()
    token = set_request_id(existing or new_request_id())
    try:
        update_type = str(update.get("type") or "") if isinstance(update, dict) else ""
        logger.info(
            "vk_update",
            extra={
                "event": "vk_update",
                "platform": "vk",
                "update_type": update_type,
                "update_id": update.get("event_id") if isinstance(update, dict) else None,
                "group_id": group_id,
            },
        )
        return await _dispatch_update_impl(
            update,
            group_id=group_id,
            org_id=org_id,
            client=client,
            executor=executor,
            ensured=ensured,
        )
    finally:
        logger.info(
            "vk_update_done",
            extra={
                "event": "vk_update_done",
                "platform": "vk",
                "duration_ms": round((time.perf_counter() - started) * 1000, 3),
            },
        )
        reset_request_id(token)


async def _dispatch_update_impl(
    update: dict[str, Any],
    *,
    group_id: str | int | None,
    org_id: int | None,
    client: Any,
    executor: Any,
    ensured: set[str] | None = None,
) -> dict[str, Any] | None:
    event = vk_update_to_event(update, group_id=group_id)
    if event is None:
        return None
    chat_id = str(event["chat"]["external_id"])
    try:
        if org_id is not None and ensured is not None and chat_id not in ensured:
            await retry_engine_call(
                lambda: client.ensure_chat(
                    org_id=int(org_id), platform="vk", external_chat_id=chat_id
                )
            )
            ensured.add(chat_id)
        if org_id is not None:
            response = await retry_engine_call(
                lambda: client.send_event_for_org(event, int(org_id))
            )
        else:
            response = await retry_engine_call(lambda: client.send_event(event))
    except EngineError as exc:
        if is_retryable_engine_error(exc):
            raise
        logger.warning("VK событие не обработано: статус %s", exc.status_code)
        return None
    message_payload = event.get("message") if isinstance(event.get("message"), dict) else {}
    await execute_and_report_actions(
        client,
        executor,
        response,
        chat_id=chat_id,
        message_id=message_payload.get("id") if message_payload else None,
    )
    return response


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
    failures = 0
    while True:
        try:
            response = await client_http.get(
                f"{VK_API}/groups.getLongPollServer",
                params={"group_id": group_id, "access_token": token, "v": VK_API_VERSION},
                timeout=VK_REQUEST_TIMEOUT,
            )
            data = response.json()
            server = data.get("response")
            if not server:
                logger.warning("VK long poll server не получен (group=%s)", group_id)
                failures += 1
                await asyncio.sleep(reconnect_delay(failures))
                continue
            failures = 0
            key = server["key"]
            ts = server["ts"]
            server_url = str(server.get("server") or "")
            if not is_allowed_vk_long_poll_url(server_url):
                logger.warning("VK long poll server отклонён белым списком (group=%s)", group_id)
                failures += 1
                await asyncio.sleep(reconnect_delay(failures))
                continue
            while True:
                poll = await client_http.get(
                    server_url,
                    params={"act": "a_check", "key": key, "ts": ts, "wait": 25},
                    timeout=VK_LONG_POLL_TIMEOUT,
                )
                poll_data = poll.json()
                if "failed" in poll_data:
                    if poll_data["failed"] == 1:
                        ts = poll_data.get("ts", ts)
                        continue
                    break
                next_ts = poll_data.get("ts", ts)
                try:
                    for update in poll_data.get("updates", []):
                        if not isinstance(update, dict):
                            continue
                        await dispatch_update(
                            update,
                            group_id=group_id,
                            org_id=int(org_id) if org_id is not None else None,
                            client=client,
                            executor=executor,
                            ensured=ensured,
                        )
                except EngineError as exc:
                    if not is_retryable_engine_error(exc):
                        raise
                    # Не подтверждаем батч новым ts: следующий poll повторит его с прежнего ts,
                    # сохраняя порядок (ранее доставленные события отсеет ingress dedup).
                    logger.warning("VK батч не подтверждён (503), повтор с прежнего ts")
                    await asyncio.sleep(5)
                    continue
                ts = next_ts
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            failures += 1
            delay = reconnect_delay(failures)
            logger.info(
                "VK polling ошибка (group=%s): %s, reconnect через %.1f с",
                group_id,
                type(exc).__name__,
                delay,
            )
            await asyncio.sleep(delay)


async def run_for_config(
    config: dict[str, Any], client: EngineClient, http_client: httpx.AsyncClient
) -> None:
    executor = VkAdapter(str(config["token"]))
    attempt = 0
    while True:
        try:
            await long_poll_one(config, client, executor, http_client)
            attempt = 0
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            attempt += 1
            delay = reconnect_delay(attempt)
            logger.warning(
                "VK сообщество %s переподключается после %s через %.1f с",
                config.get("group_id"),
                type(exc).__name__,
                delay,
            )
            await asyncio.sleep(delay)


async def action_queue_loop(
    client: EngineClient,
    resolve_executor: Any,
    *,
    interval: float = 5.0,
) -> None:
    while True:
        try:
            await process_action_queue(
                client,
                None,
                limit=20,
                platform="vk",
                resolve_executor=resolve_executor,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("VK очередь действий: %s", type(exc).__name__)
        await asyncio.sleep(interval)


async def main_async() -> None:
    configure_json_logging()
    settings: BotSettings = get_bot_settings()
    client = EngineClient(settings.engine_base_url, settings.internal_token)
    configs: list[dict[str, Any]] = []
    waiting_logged = False
    try:
        while True:
            try:
                data = await client.adapter_configs("vk")
                configs = list(data.get("items") or [])
            except EngineError as exc:
                logger.info("Конфигурация VK из движка недоступна: %s", exc)
            if not configs:
                configs = parse_vk_groups(settings.vk_groups)
            if not configs and settings.vk_group_token and settings.vk_group_id:
                configs = [
                    {
                        "org_id": None,
                        "group_id": settings.vk_group_id,
                        "token": settings.vk_group_token,
                    }
                ]
            if configs:
                break
            if settings.bots_dry_run:
                logger.info("BOTS_DRY_RUN: VK-адаптер не настроен, запуск пропущен")
                await client.close()
                return
            if not waiting_logged:
                logger.info("VK-адаптер ожидает подключения VK-сообщества")
                waiting_logged = True
            await asyncio.sleep(30)
        executors = {
            (int(config["org_id"]) if config.get("org_id") is not None else None): VkAdapter(
                str(config["token"])
            )
            for config in configs
        }
        fallback_executor = executors.get(None) or (
            next(iter(executors.values())) if len(executors) == 1 else None
        )

        def resolve_executor(org_id: Any) -> VkAdapter | None:
            if org_id is not None:
                try:
                    selected = executors.get(int(org_id))
                except (TypeError, ValueError):
                    selected = None
                if selected is not None:
                    return selected
            return fallback_executor

        async with httpx.AsyncClient(timeout=30.0) as http_client:
            queue_task = asyncio.create_task(action_queue_loop(client, resolve_executor))
            tasks = [
                asyncio.create_task(run_for_config(config, client, http_client))
                for config in configs
            ]
            try:
                await asyncio.gather(*tasks)
            finally:
                queue_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await queue_task
                for task in tasks:
                    task.cancel()
    finally:
        await client.close()


def main() -> None:
    asyncio.run(main_async())


if __name__ == "__main__":
    main()
