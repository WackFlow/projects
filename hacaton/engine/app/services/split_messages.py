"""Short-lived fragments; access is serialized by the ingress chat lock."""

import hashlib
import json
import time
from dataclasses import dataclass

from app.cache.base import Cache
from app.core.security import decrypt_secret, encrypt_secret

TTL = 15
LIMIT = 5
SHORT = 20


@dataclass(frozen=True)
class Fragment:
    id: str
    text: str
    at: float


@dataclass
class SplitWindow:
    cache: Cache
    key: str
    parts: list[Fragment]

    @classmethod
    async def load(
        cls, cache: Cache, *, sender_hash: str, shadow: bool, message_id: str, text: str
    ) -> "SplitWindow":
        key = f"split:{int(shadow)}:{sender_hash}"
        now = time.time()
        parts: list[Fragment] = []
        token = await cache.get(key)
        if isinstance(token, str) and token.isascii():
            # Authenticate IDs together with the text and tenant/sender binding.
            raw = decrypt_secret(token)
            if raw:
                data = json.loads(raw)
                if data.get("key") == key:
                    parts = [Fragment(**item) for item in data["parts"]]
        parts = [p for p in parts if p.id != message_id and 0 <= now - p.at < TTL]
        parts.append(Fragment(message_id, text.strip(), now))
        return cls(cache, key, parts[-LIMIT:])

    async def save(self) -> None:
        data = {"key": self.key, "parts": [vars(p) for p in self.parts]}
        await self.cache.set(self.key, encrypt_secret(json.dumps(data)), ttl_seconds=TTL)

    async def clear(self) -> None:
        await self.cache.delete(self.key)

    @property
    def ids(self) -> list[str]:
        return [p.id for p in self.parts]

    def forms(self) -> dict[str, str]:
        if len(self.parts) < 2:
            return {}
        texts = [p.text for p in self.parts]
        return {"joined": " ".join(texts), "glued": "".join(texts)}

    def suffixes(self) -> list["SplitWindow"]:
        return [
            SplitWindow(self.cache, self.key, self.parts[-size:])
            for size in range(2, len(self.parts) + 1)
        ]

    def dedup_id(self, form: str) -> str:
        payload = json.dumps([self.key, self.ids, form, self.forms()[form]])
        return "split:" + hashlib.sha256(payload.encode()).hexdigest()
