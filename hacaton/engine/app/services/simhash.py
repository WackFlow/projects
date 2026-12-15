"""64-bit normalized-shingle SimHash и rolling-окно кластеризации кампаний."""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from app.cache.base import Cache
from app.config import get_settings
from app.pipeline.normalize import normalize_text


@dataclass(slots=True)
class SimhashResult:
    simhash: str
    cluster_id: str
    matched: bool
    cluster_size: int


def shingles(text: str, size: int = 3) -> list[str]:
    words = normalize_text(text).split()
    if not words:
        return []
    n = max(1, int(size))
    if len(words) <= n:
        return [" ".join(words)]
    return [" ".join(words[index : index + n]) for index in range(len(words) - n + 1)]


def simhash64(text: str, *, shingle_size: int = 3) -> int:
    parts = shingles(text, shingle_size)
    if not parts:
        return 0
    weights = [0] * 64
    for part in parts:
        digest = hashlib.sha1(part.encode("utf-8")).digest()
        value = int.from_bytes(digest[:8], "big", signed=False)
        for bit in range(64):
            weights[bit] += 1 if (value >> bit) & 1 else -1
    result = 0
    for bit in range(64):
        if weights[bit] > 0:
            result |= 1 << bit
    return result


def hamming_distance(left: int, right: int) -> int:
    return (left ^ right).bit_count()


async def assign_simhash_cluster(
    cache: Cache,
    *,
    text: str,
    org_id: int,
    network_id: int | None = None,
    now: datetime | None = None,
) -> SimhashResult | None:
    settings = get_settings()
    normalized = normalize_text(text)
    if not normalized.strip():
        return None
    shingle_size = max(1, int(settings.simhash_shingle_size))
    radius = max(0, min(64, int(settings.simhash_hamming_radius)))
    window = max(60, int(settings.simhash_window_seconds))
    value = simhash64(text, shingle_size=shingle_size)
    hash_hex = f"{value:016x}"
    moment = now or datetime.now(UTC)
    timestamp = int(moment.timestamp())
    scoped = cache.scope(org_id=org_id)
    keys = ["simhash:org"]
    if network_id is not None:
        keys.append(f"simhash:net:{int(network_id)}")

    matched_cluster: str | None = None
    matched_size = 0
    for key in keys:
        entries = await scoped.get_list(key)
        # Count only current members of the selected cluster, not a historical
        # running total. The same records may also be present in the network list.
        sizes: dict[str, int] = {}
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            try:
                entry_ts = int(entry.get("ts") or 0)
                entry_hash = int(str(entry.get("h") or "0"), 16)
            except (TypeError, ValueError):
                continue
            if timestamp - entry_ts > window:
                continue
            cluster_id = str(entry.get("c") or "")
            if not cluster_id:
                continue
            sizes[cluster_id] = sizes.get(cluster_id, 0) + 1
            if matched_cluster is None and hamming_distance(value, entry_hash) <= radius:
                matched_cluster = cluster_id
        if matched_cluster:
            matched_size = sizes[matched_cluster] + 1
            break

    cluster_id = matched_cluster or f"sim-{org_id}-{hash_hex[:10]}"
    record: dict[str, Any] = {
        "h": hash_hex,
        "c": cluster_id,
        "ts": timestamp,
        "n": matched_size if matched_cluster else 1,
    }
    for key in keys:
        await scoped.push_bounded(key, record, max_len=200, ttl_seconds=window)
    return SimhashResult(
        simhash=hash_hex,
        cluster_id=cluster_id,
        matched=matched_cluster is not None,
        cluster_size=matched_size if matched_cluster else 1,
    )


def time_now_for_tests() -> float:
    return time.time()
