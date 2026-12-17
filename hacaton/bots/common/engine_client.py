"""Асинхронный HTTP-клиент движка для ботов."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

from bots.common.actions import ActionResult, execute_actions
from bots.common.logging_config import current_request_id, new_request_id

logger = logging.getLogger(__name__)


class EngineError(RuntimeError):
    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class EngineClient:
    def __init__(
        self,
        base_url: str,
        internal_token: str,
        *,
        timeout: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.internal_token = internal_token
        self.timeout = timeout
        self._transport = transport
        self._client: httpx.AsyncClient | None = None

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self.base_url,
                timeout=self.timeout,
                transport=self._transport,
            )
        return self._client

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def _headers(self, *, internal: bool = True) -> dict[str, str]:
        headers: dict[str, str] = {
            "X-Request-ID": current_request_id() or new_request_id(),
        }
        if internal:
            headers["X-Internal-Token"] = self.internal_token
        return headers

    async def _post(
        self, path: str, payload: dict[str, Any], *, internal: bool = True
    ) -> dict[str, Any]:
        headers = self._headers(internal=internal)
        try:
            response = await self._get_client().post(path, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise EngineError(f"Движок недоступен: {exc}") from exc
        if response.status_code >= 400:
            detail = response.text[:300]
            import contextlib

            with contextlib.suppress(ValueError):
                detail = str(response.json().get("detail", detail))
            raise EngineError(detail, response.status_code)
        data = response.json()
        if not isinstance(data, dict):
            raise EngineError("Неожиданный ответ движка")
        return data

    async def _get(self, path: str, *, internal: bool = True) -> dict[str, Any]:
        headers = self._headers(internal=internal)
        try:
            response = await self._get_client().get(path, headers=headers)
        except httpx.HTTPError as exc:
            raise EngineError(f"Движок недоступен: {exc}") from exc
        if response.status_code >= 400:
            raise EngineError(response.text[:300], response.status_code)
        data = response.json()
        return data if isinstance(data, dict) else {"data": data}

    # --- события и команды ---

    async def send_event(self, event: dict[str, Any]) -> dict[str, Any]:
        return await self._post("/internal/events", event)

    async def media_plan(self, event: dict[str, Any]) -> str | None:
        response = await self._post("/internal/media-plan", event)
        plan = response.get("plan")
        return plan if isinstance(plan, str) else None

    async def send_command(self, command: dict[str, Any]) -> dict[str, Any]:
        return await self._post("/internal/commands", command)

    async def report_member(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._post("/internal/protection/report", payload)

    async def decide_report(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._post("/internal/protection/decision", payload)

    async def night_jobs(self) -> dict[str, Any]:
        return await self._get("/internal/protection/night")

    async def update_night(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._post("/internal/protection/night", payload)

    async def report_action_results(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        return await self._post("/internal/action-results", {"items": items})

    async def get_action_queue(
        self, limit: int = 20, *, platform: str = "telegram"
    ) -> list[dict[str, Any]]:
        data = await self._get(f"/internal/action-queue?platform={platform}&limit={int(limit)}")
        items = data.get("items", [])
        return list(items) if isinstance(items, list) else []

    async def complete_action_queue_item(
        self,
        execution_id: int,
        *,
        ok: bool,
        detail: str = "",
        error_type: str = "",
        error_code: int | None = None,
        idempotency_key: str | None = None,
        retry_after_seconds: float | None = None,
        http_status: int | None = None,
        claim_generation: int | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "ok": bool(ok),
            "detail": detail,
            "error_type": error_type,
            "error_code": error_code,
        }
        if idempotency_key is not None:
            payload["idempotency_key"] = idempotency_key
        if retry_after_seconds is not None:
            payload["retry_after_seconds"] = retry_after_seconds
        if http_status is not None:
            payload["http_status"] = http_status
        if claim_generation is not None:
            payload["claim_generation"] = claim_generation
        return await self._post(
            f"/internal/action-queue/{execution_id}/result",
            payload,
        )

    async def migrate_chat(
        self, *, external_chat_id: str, migrate_to_chat_id: str
    ) -> dict[str, Any]:
        return await self._post(
            "/internal/migrate-chat",
            {"external_chat_id": external_chat_id, "migrate_to_chat_id": migrate_to_chat_id},
        )

    async def unlink_chat(self, *, external_chat_id: str, actor_telegram_id: int) -> dict[str, Any]:
        return await self._post(
            "/internal/unlink-chat",
            {"external_chat_id": external_chat_id, "actor_telegram_id": actor_telegram_id},
        )

    async def link_chat(
        self,
        *,
        code: str,
        platform: str,
        external_chat_id: str,
        title: str | None = None,
        actor_telegram_id: int | None = None,
    ) -> dict[str, Any]:
        return await self._post(
            "/internal/link-chat",
            {
                "code": code,
                "platform": platform,
                "external_chat_id": external_chat_id,
                "title": title,
                "actor_telegram_id": actor_telegram_id,
            },
        )

    # --- Конфигуратор ---

    async def config_start(
        self, telegram_id: int, username: str | None, name: str | None
    ) -> dict[str, Any]:
        return await self._post(
            "/internal/config/start",
            {"telegram_id": telegram_id, "username": username, "name": name},
        )

    async def confirm_auth_deeplink(
        self,
        auth_token: str,
        telegram_id: int,
        username: str | None = None,
        name: str | None = None,
    ) -> dict[str, Any]:
        return await self._post(
            "/internal/auth/deeplink/confirm",
            {
                "auth_token": auth_token,
                "telegram_id": telegram_id,
                "username": username,
                "name": name,
            },
        )

    async def issue_auth_code(
        self,
        telegram_id: int,
        username: str | None = None,
        name: str | None = None,
    ) -> dict[str, Any]:
        return await self._post(
            "/internal/auth/code/issue",
            {"telegram_id": telegram_id, "username": username, "name": name},
        )

    async def config_organizations(self, telegram_id: int) -> dict[str, Any]:
        return await self._post("/internal/config/organizations", {"telegram_id": telegram_id})

    async def config_create_organization(self, telegram_id: int, name: str) -> dict[str, Any]:
        return await self._post(
            "/internal/config/organizations/create",
            {"telegram_id": telegram_id, "name": name},
        )

    async def config_select_organization(self, telegram_id: int, org_id: int) -> dict[str, Any]:
        return await self._post(
            "/internal/config/organizations/select",
            {"telegram_id": telegram_id, "org_id": org_id},
        )

    async def config_rename_organization(
        self, telegram_id: int, org_id: int, name: str
    ) -> dict[str, Any]:
        return await self._post(
            "/internal/config/organizations/rename",
            {"telegram_id": telegram_id, "org_id": org_id, "name": name},
        )

    async def config_organization_decision(
        self, org_id: int, telegram_id: int, decision: str
    ) -> dict[str, Any]:
        if decision not in {"approve", "reject"}:
            raise ValueError("decision: approve или reject")
        return await self._post(
            f"/internal/config/organizations/{int(org_id)}/decision",
            {"telegram_id": telegram_id, "decision": decision},
        )

    async def decide_organization(
        self, org_id: int, telegram_id: int, decision: str
    ) -> dict[str, Any]:
        """Псевдоним для config_organization_decision (решение суперадмина по заявке)."""
        return await self.config_organization_decision(org_id, telegram_id, decision)

    async def config_me(self, telegram_id: int) -> dict[str, Any]:
        return await self._post("/internal/config/me", {"telegram_id": telegram_id})

    async def notifications_pending(self, limit: int = 50) -> dict[str, Any]:
        return await self._get(f"/internal/notifications/pending?limit={int(limit)}")

    async def notification_result(
        self, notification_id: int, ok: bool, error: str = ""
    ) -> dict[str, Any]:
        return await self._post(
            f"/internal/notifications/{int(notification_id)}/result",
            {"ok": bool(ok), "error": error},
        )

    async def config_magic_link(self, telegram_id: int) -> dict[str, Any]:
        return await self._post("/internal/config/magic-link", {"telegram_id": telegram_id})

    async def config_chat_link_code(self, telegram_id: int) -> dict[str, Any]:
        return await self._post("/internal/config/chat-link-code", {"telegram_id": telegram_id})

    async def config_chats(self, telegram_id: int) -> dict[str, Any]:
        return await self._post("/internal/config/chats", {"telegram_id": telegram_id})

    async def config_chat_settings(
        self, telegram_id: int, external_chat_id: str, **fields: Any
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "telegram_id": telegram_id,
            "external_chat_id": external_chat_id,
            **fields,
        }
        return await self._post("/internal/config/chat-settings", payload)

    async def config_incidents(
        self, telegram_id: int, after_id: int = 0, limit: int = 10
    ) -> dict[str, Any]:
        return await self._post(
            "/internal/config/incidents",
            {"telegram_id": telegram_id, "after_id": after_id, "limit": limit},
        )

    # --- Поддержка ---

    async def support_ticket(
        self, telegram_id: int, username: str | None, text: str, incident_id: int | None = None
    ) -> dict[str, Any]:
        return await self._post(
            "/internal/support/ticket",
            {
                "telegram_id": telegram_id,
                "username": username,
                "text": text,
                "incident_id": incident_id,
            },
        )

    async def support_appeal(
        self, telegram_id: int, username: str | None, incident_id: int, text: str = ""
    ) -> dict[str, Any]:
        return await self._post(
            "/internal/support/appeal",
            {
                "telegram_id": telegram_id,
                "username": username,
                "incident_id": incident_id,
                "text": text,
            },
        )

    async def support_tickets(self, telegram_id: int) -> dict[str, Any]:
        return await self._post("/internal/support/tickets", {"telegram_id": telegram_id})

    async def support_pending(self, telegram_id: int) -> dict[str, Any]:
        return await self._post("/internal/support/pending", {"telegram_id": telegram_id})

    async def support_pending_all(self, limit: int = 50) -> dict[str, Any]:
        return await self._get(f"/internal/support/pending-all?limit={int(limit)}")

    async def support_ticket_status(
        self, telegram_id: int, ticket_id: int, status: str
    ) -> dict[str, Any]:
        return await self._post(
            "/internal/support/ticket-status",
            {"telegram_id": telegram_id, "ticket_id": ticket_id, "status": status},
        )

    async def support_delivered(self, telegram_id: int, ticket_ids: list[int]) -> dict[str, Any]:
        return await self._post(
            "/internal/support/delivered",
            {"telegram_id": telegram_id, "ticket_ids": ticket_ids},
        )

    async def adapter_configs(self, platform: str) -> dict[str, Any]:
        return await self._get(f"/internal/adapters/{platform}")

    async def ensure_chat(
        self, *, org_id: int, platform: str, external_chat_id: str, title: str | None = None
    ) -> dict[str, Any]:
        return await self._post(
            "/internal/chats/ensure",
            {
                "org_id": org_id,
                "platform": platform,
                "external_chat_id": external_chat_id,
                "title": title,
            },
        )

    async def send_event_for_org(self, event: dict[str, Any], org_id: int) -> dict[str, Any]:
        return await self._post(f"/internal/events-for-org?org_id={org_id}", event)


async def process_action_queue(
    client: Any,
    executor: Any,
    limit: int = 20,
    *,
    platform: str = "telegram",
    resolve_executor: Any = None,
) -> int:
    """Исполняет элементы очереди массовых действий и отмечает результат в движке."""
    try:
        if platform == "telegram":
            items = await client.get_action_queue(limit=limit)
        else:
            items = await client.get_action_queue(limit=limit, platform=platform)
    except Exception as exc:
        logger.warning("Не удалось получить очередь действий: %s", exc)
        return 0
    processed = 0
    for item in items or []:
        if not isinstance(item, dict):
            continue
        action = item.get("action")
        if not isinstance(action, dict):
            logger.warning("Некорректный элемент очереди действий: %s", item.get("id"))
            continue
        selected_executor = executor
        if callable(resolve_executor):
            selected_executor = resolve_executor(item.get("org_id"))
        idempotency_key = item.get("idempotency_key")
        extra: dict[str, Any] = {}
        if isinstance(idempotency_key, str) and idempotency_key:
            extra["idempotency_key"] = idempotency_key
        claim_generation = item.get("claim_generation")
        fence: dict[str, Any] = {}
        if isinstance(claim_generation, int) and not isinstance(claim_generation, bool):
            extra["claim_generation"] = claim_generation
            fence["claim_generation"] = claim_generation
        if selected_executor is None:
            await client.complete_action_queue_item(
                item["id"],
                ok=False,
                detail="Адаптер для организации не настроен",
                error_type="not_configured",
                **fence,
                **({"idempotency_key": idempotency_key} if idempotency_key else {}),
            )
            processed += 1
            continue
        try:
            from bots.common.telegram import TelegramExecutor

            if isinstance(
                selected_executor, TelegramExecutor
            ) and not await selected_executor.can_execute(int(item["chat_id"]), [action]):
                results = [
                    ActionResult(
                        action["type"],
                        False,
                        "Проверьте права администратора Telegram у бота",
                        "MissingBotRights",
                    )
                ]
            else:
                results = await execute_actions(
                    [action],
                    selected_executor,
                    chat_id=str(item.get("chat_id") or ""),
                    idempotency_key=extra.get("idempotency_key"),
                )
            if results:
                result = results[0]
            else:
                result = ActionResult(str(action.get("type", "")), False, "результат не получен")
            completion_extra: dict[str, Any] = {}
            if isinstance(idempotency_key, str) and idempotency_key:
                completion_extra["idempotency_key"] = idempotency_key
            completion_extra.update(fence)
            if result.retry_after_seconds is not None:
                completion_extra["retry_after_seconds"] = result.retry_after_seconds
            await client.complete_action_queue_item(
                item["id"],
                ok=result.ok,
                detail=result.detail,
                error_type=result.error_type,
                error_code=result.error_code,
                **completion_extra,
            )
            processed += 1
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Ошибка обработки элемента очереди %s: %s", item.get("id"), exc)
    return processed
