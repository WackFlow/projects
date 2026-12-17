"""SHA-256 reputation only. A miss or an unavailable provider is not a clean bill of health."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from datetime import timedelta

import httpx
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache.base import get_cache
from app.config import get_settings, verification_mode
from app.core.security import decrypt_secret
from app.models.entities import AntivirusVerdict, Organization, utcnow

_MB = "MalwareBazaar"
_VT = "VirusTotal"
_MAX_RESPONSE = 1024 * 1024
_SLOTS = asyncio.Semaphore(8)


def _parse(provider: str, digest: str, body: object) -> bool | None:
    if not isinstance(body, dict):
        return None
    data = body.get("data")
    if provider == _MB:
        if body.get("query_status") == "hash_not_found":
            return False
        if body.get("query_status") == "ok" and isinstance(data, list):
            for record in data:
                if isinstance(record, dict) and record.get("sha256_hash") == digest:
                    return True
        return None
    if not isinstance(data, dict) or data.get("id") != digest or data.get("type") != "file":
        return None
    attrs = data.get("attributes")
    if not isinstance(attrs, dict) or attrs.get("sha256", digest) != digest:
        return None
    stats = attrs.get("last_analysis_stats")
    count = stats.get("malicious") if isinstance(stats, dict) else None
    # A single engine hit or a suspicious-only result is insufficient for deletion.
    return count >= 2 if type(count) is int and count >= 0 else None


async def _lookup(provider: str, digest: str, key: str) -> bool | None:
    headers = {"Accept-Encoding": "identity"}
    if provider == _MB:
        method, url = "POST", "https://mb-api.abuse.ch/api/v1/"
        form = {"query": "get_info", "hash": digest}
        if key:
            headers["Auth-Key"] = key
    else:
        method, url = "GET", f"https://www.virustotal.com/api/v3/files/{digest}"
        form = None
        headers["x-apikey"] = key
    async with (
        httpx.AsyncClient(timeout=2, trust_env=False, follow_redirects=False) as client,
        client.stream(method, url, headers=headers, data=form) as response,
    ):
        not_found = response.status_code == 404 and provider == _VT
        if (response.status_code != 200 and not not_found) or response.headers.get(
            "content-encoding", "identity"
        ) != "identity":
            return None
        raw = bytearray()
        async for chunk in response.aiter_bytes():
            if len(raw) + len(chunk) > _MAX_RESPONSE:
                return None
            raw.extend(chunk)
        body = json.loads(raw)
        if not_found:
            # Only a provider-confirmed miss is cacheable, not a gateway's 404.
            error = body.get("error") if isinstance(body, dict) else None
            if isinstance(error, dict) and error.get("code") == "NotFoundError":
                return False
            return None
        return _parse(provider, digest, body)


async def _check(
    session: AsyncSession, org_id: int, provider: str, digest: str, key: str
) -> bool | None:
    cache = get_cache()
    name = f"av:v1:{provider}:{digest}"
    cached = await cache.get(name)
    if isinstance(cached, bool):
        return cached
    now = utcnow()
    row = await session.scalar(
        select(AntivirusVerdict).where(
            AntivirusVerdict.provider == provider,
            AntivirusVerdict.digest == digest,
            AntivirusVerdict.expires_at > now,
        )
    )
    if row is not None:
        await cache.set(name, row.malicious, max(1, int((row.expires_at - now).total_seconds())))
        return row.malicious

    if verification_mode() or _SLOTS.locked():
        return None
    if await cache.incr(f"av:org:{org_id}:{provider}", 60) > 10:
        return None
    # Charge all tenants sharing a credential to one budget, never store the key.
    budget = f"av:quota:{provider}:{hashlib.sha256(key.encode()).hexdigest()}"
    if await cache.incr(f"{budget}:minute", 60) > (4 if provider == _VT else 30):
        return None
    if provider == _VT and await cache.incr(f"{budget}:day", 86400) > 500:
        return None
    try:
        async with asyncio.timeout(2.5), _SLOTS:
            result = await _lookup(provider, digest, key)
    except (TimeoutError, httpx.HTTPError, ValueError, RecursionError):
        return None
    if result is None:
        return None

    ttl = 86400 if result else 900
    expires = utcnow() + timedelta(seconds=ttl)
    await cache.set(name, result, ttl)
    # Bound cleanup per miss. The caller owns the transaction.
    expired = (
        select(AntivirusVerdict.digest)
        .where(AntivirusVerdict.provider == provider, AntivirusVerdict.expires_at <= now)
        .limit(10)
        .with_for_update(skip_locked=True)
    )
    await session.execute(
        delete(AntivirusVerdict)
        .where(AntivirusVerdict.provider == provider, AntivirusVerdict.digest.in_(expired))
        .execution_options(synchronize_session=False)
    )
    await session.execute(
        insert(AntivirusVerdict)
        .values(provider=provider, digest=digest, malicious=result, expires_at=expires)
        .on_conflict_do_update(
            index_elements=["provider", "digest"],
            set_={"malicious": result, "expires_at": expires},
        )
    )
    return result


async def scan_hash(session: AsyncSession, org: Organization, digest: str) -> str | None:
    if org.is_demo or org.status != "approved" or org.deleted_at is not None:
        return None
    if not re.fullmatch(r"[a-fA-F0-9]{64}", digest):
        return None
    digest = digest.lower()
    settings = get_settings()
    if await _check(session, org.id, _MB, digest, settings.malwarebazaar_auth_key.strip()):
        return _MB
    key = (
        decrypt_secret(org.virustotal_api_key_enc)
        if org.virustotal_api_key_enc
        else settings.virustotal_api_key.strip()
    )
    if key and await _check(session, org.id, _VT, digest, key):
        return _VT
    return None
