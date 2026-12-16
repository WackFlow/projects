"""Provider-bound credentials. Never use a tenant URL or a public catalog as a key probe."""

import asyncio
import re

import httpx

from app.core.llm_security import validate_llm_base_url
from app.core.security import decrypt_secret
from app.services.llm_presets import llm_presets

BASE_URLS: dict[str, str] = {
    item["provider"]: item["base_url"]
    for item in llm_presets()
    if item["provider"] in {"nanogpt", "openai", "openrouter"}
}
KEY_PATTERN = re.compile(r"[!-~]{8,512}")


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
                    return "balance" in data or "usd_balance" in data
                return isinstance(data.get("data"), list if provider == "openai" else dict)
    except Exception:
        # Neither provider response bodies nor request exceptions are safe diagnostics.
        return False
