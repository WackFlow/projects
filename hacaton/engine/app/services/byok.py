"""Organization-owned credentials, protocol endpoints and model discovery."""

import asyncio
import json
import math
import re
import socket
from urllib.parse import urlsplit

import httpx

from app.core.llm_security import _is_public_address, validate_llm_base_url
from app.core.security import decrypt_secret
from app.models.entities import Organization
from app.pipeline.links import UnsafeUrlError
from app.services.llm_presets import llm_presets

BASE_URLS: dict[str, str] = {
    item["provider"]: item["base_url"]
    for item in llm_presets()
    if item["provider"] in {"nanogpt", "openai", "openrouter"}
}
KEY_PATTERN = re.compile(r"[!-~]{8,512}")
MODEL_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}")


def normalize_base(value: str) -> str:
    value = value.strip().rstrip("/")
    try:
        parts = urlsplit(value)
        if (
            not value.startswith("https://")
            or not parts.hostname
            or parts.port not in (443, None)
            or not re.fullmatch(r"[A-Za-z0-9.-]+(?::443)?", parts.netloc)
            or not re.fullmatch(r"[A-Za-z0-9._~/-]*", parts.path)
            or any(p in {".", ".."} for p in parts.path.split("/"))
            or any(c in value for c in "?#\r\n\t")
        ):
            raise ValueError
        validate_llm_base_url(value, resolve_dns=False)
    except ValueError:
        raise UnsafeUrlError("Недопустимый базовый URL API") from None
    return "https://" + parts.hostname + parts.path


def connection(org: Organization) -> tuple[str, str]:
    # Older provider IDs always use their preset, never a coexisting legacy /llm URL.
    stored = org.byok_provider or ""
    if stored in BASE_URLS:
        return "openai", BASE_URLS[stored]
    if stored in {"protocol:openai", "protocol:anthropic"} and org.llm_base_url:
        try:
            return stored.removeprefix("protocol:"), normalize_base(org.llm_base_url)
        except UnsafeUrlError:
            pass
    return "", ""


def headers(protocol: str, key: str) -> dict[str, str]:
    if protocol == "anthropic":
        auth = {"x-api-key": key, "anthropic-version": "2023-06-01"}
    else:
        auth = {"Authorization": f"Bearer {key}"}
    return {**auth, "Accept-Encoding": "identity"}


async def request_target(base_url: str, path: str) -> tuple[str, dict[str, str], dict[str, str]]:
    """Connect to a checked public address; retain hostname for HTTP and TLS verification."""
    base = normalize_base(base_url)
    url = httpx.URL(base + path)
    try:
        results = await asyncio.get_running_loop().getaddrinfo(
            url.host, 443, type=socket.SOCK_STREAM
        )
    except (OSError, UnicodeError):
        raise UnsafeUrlError("Хост API недоступен") from None
    addresses = [str(info[4][0]) for info in results]
    if not addresses or not all(_is_public_address(ip) for ip in addresses):
        raise UnsafeUrlError("Требуется публичный адрес API")
    ip = next((ip for ip in addresses if ":" not in ip), addresses[0])
    return str(url.copy_with(host=ip)), {"Host": url.host}, {"sni_hostname": url.host}


async def models(protocol: str, base: str, key: str) -> list[str]:
    ids: set[str] = set()
    async with (
        asyncio.timeout(8),
        httpx.AsyncClient(timeout=5, follow_redirects=False, trust_env=False) as client,
    ):
        url, host, extensions = await request_target(base, "/models")
        params = {"limit": "100"} if protocol == "anthropic" else {}
        for _ in range(10):
            async with client.stream(
                "GET",
                url,
                params=params,
                headers={**headers(protocol, key), **host},
                extensions=extensions,
            ) as response:
                if (
                    response.status_code != 200
                    or response.headers.get("content-encoding", "identity") != "identity"
                ):
                    raise ValueError("catalog unavailable")
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(body) + len(chunk) > 4 * 1024 * 1024:
                        raise ValueError("catalog too large")
                    body.extend(chunk)
            page = json.loads(body)
            if (
                not isinstance(page, dict)
                or page.get("error")
                or not isinstance(page.get("data"), list)
            ):
                raise ValueError("invalid catalog")
            for item in page["data"]:
                model = item.get("id") if isinstance(item, dict) else None
                if isinstance(model, str) and MODEL_PATTERN.fullmatch(model) and key not in model:
                    ids.add(model)
                if len(ids) >= 5000:
                    return sorted(ids)
            if protocol != "anthropic" or not page.get("has_more"):
                break
            cursor = page.get("last_id")
            if not isinstance(cursor, str) or cursor not in ids or params.get("after_id") == cursor:
                raise ValueError("invalid cursor")
            params["after_id"] = cursor
    return sorted(ids)


def saved_key(ciphertext: str | None) -> str:
    if not ciphertext or not ciphertext.isascii():
        return ""
    key = decrypt_secret(ciphertext)
    return key if KEY_PATTERN.fullmatch(key) else ""


async def probe(provider: str, key: str) -> bool:
    method = "GET"
    headers = {"Authorization": f"Bearer {key}"}
    if provider == "nanogpt":
        method = "POST"
        url = "https://nano-gpt.com/api/check-balance"
        headers = {"x-api-key": key}
    elif provider == "openrouter":
        url = BASE_URLS[provider] + "/key"
    elif provider == "openai":
        url = BASE_URLS[provider] + "/models"
    else:
        return False
    try:
        async with asyncio.timeout(6):
            await asyncio.to_thread(validate_llm_base_url, url)
            async with httpx.AsyncClient(
                timeout=5, follow_redirects=False, trust_env=False
            ) as client:
                response = await client.request(method, url, headers=headers)
                if response.status_code != 200:
                    return False
                data = response.json()
                if not isinstance(data, dict) or data.get("error"):
                    return False
                if provider == "nanogpt":
                    for field in ("balance", "usd_balance"):
                        value = data.get(field)
                        if isinstance(value, (int, float, str)) and not isinstance(value, bool):
                            try:
                                if math.isfinite(float(value)):
                                    return True
                            except (ValueError, OverflowError):
                                continue
                    return False
                return isinstance(data.get("data"), list if provider == "openai" else dict)
    except Exception:
        # Neither provider response bodies nor request exceptions are safe diagnostics.
        return False
