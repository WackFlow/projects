"""Face control и оценка риска вступления, внешняя репутация с allowlist и fail-open."""

from __future__ import annotations

import contextlib
import math
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from app.cache.base import Cache
from app.core.circuit_breaker import get_circuit_breaker
from app.models.entities import DEFAULT_FACE_CONTROL

ALLOWED_REPUTATION_HOSTS = {"api.cas.chat", "api.lols.bot"}
EXTERNAL_TIMEOUT_SECONDS = 1.5
EXTERNAL_CACHE_TTL_SECONDS = 86400
EXTERNAL_BREAKER_FAILURE_THRESHOLD = 5
EXTERNAL_BREAKER_RECOVERY_SECONDS = 30.0

# user_id -> примерная дата создания аккаунта (год, месяц, день)
ACCOUNT_AGE_CALIBRATION: list[tuple[int, tuple[int, int, int]]] = [
    (0, (2012, 1, 1)),
    (10_000_000, (2013, 8, 1)),
    (100_000_000, (2015, 1, 1)),
    (300_000_000, (2017, 1, 1)),
    (500_000_000, (2018, 1, 1)),
    (700_000_000, (2019, 1, 1)),
    (1_100_000_000, (2020, 6, 1)),
    (1_600_000_000, (2021, 6, 1)),
    (2_200_000_000, (2022, 6, 1)),
    (3_200_000_000, (2023, 6, 1)),
    (4_500_000_000, (2024, 6, 1)),
    (6_000_000_000, (2025, 3, 1)),
    (7_500_000_000, (2026, 6, 1)),
]

_NAME_KEYWORDS = (
    "admin",
    "moderator",
    "support",
    "bot",
    "админ",
    "модератор",
    "поддержка",
    "бот",
)
_RANDOM_NAME_RE = re.compile(r"[a-zA-Zа-яА-Я]+\d+|\d+[a-zA-Zа-яА-Я]+|\d{4,}")


def _username_keyword(name: str) -> bool:
    lowered = name.lower()
    return any(word in lowered for word in _NAME_KEYWORDS)


def _calendar_datetime(year: int, month: int, day: int = 1) -> datetime:
    return datetime(year, month, day, tzinfo=UTC)


def estimate_account_creation(user_id: str | int) -> datetime:
    """Линейно интерполировать примерную дату создания аккаунта по user_id."""
    try:
        numeric = float(str(user_id).strip())
    except (TypeError, ValueError):
        return _calendar_datetime(*ACCOUNT_AGE_CALIBRATION[-1][1])
    if not math.isfinite(numeric):
        return _calendar_datetime(*ACCOUNT_AGE_CALIBRATION[-1][1])
    first_id, first_ymd = ACCOUNT_AGE_CALIBRATION[0]
    if numeric <= first_id:
        return _calendar_datetime(*first_ymd)
    last_id, last_ymd = ACCOUNT_AGE_CALIBRATION[-1]
    if numeric >= last_id:
        return _calendar_datetime(*last_ymd)
    for index in range(len(ACCOUNT_AGE_CALIBRATION) - 1):
        left_id, left_ymd = ACCOUNT_AGE_CALIBRATION[index]
        right_id, right_ymd = ACCOUNT_AGE_CALIBRATION[index + 1]
        if left_id <= numeric <= right_id:
            left_dt = _calendar_datetime(*left_ymd)
            right_dt = _calendar_datetime(*right_ymd)
            ratio = (numeric - left_id) / (right_id - left_id)
            seconds = (right_dt - left_dt).total_seconds() * ratio
            return left_dt + timedelta(seconds=seconds)
    return _calendar_datetime(*last_ymd)


def estimate_account_age_days(user_id: str | int, now: datetime | None = None) -> int:
    """Оценка возраста аккаунта в днях без сетевых вызовов (0 мс без API)."""
    moment = now or datetime.now(UTC)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    created = estimate_account_creation(user_id)
    return max(0, int((moment - created).total_seconds() // 86400))


def name_pattern_score(name: str | None) -> int:
    """Штрафные баллы за подозрительный паттерн имени (без учёта username)."""
    return _name_pattern_details(name)[0]


def _name_pattern_details(name: str | None) -> tuple[int, list[str]]:
    score = 0
    factors: list[str] = []
    raw = (name or "").strip()
    if not raw:
        return 15, ["empty_name"]
    if _username_keyword(raw):
        score += 40
        factors.append("name_keyword")
    if any(ch.isdigit() for ch in raw):
        score += 10
        factors.append("name_has_digits")
    if _RANDOM_NAME_RE.search(raw) and len(raw) >= 5:
        score += 15
        factors.append("name_random_pattern")
    if len(raw) <= 2:
        score += 10
        factors.append("name_too_short")
    letters = [ch for ch in raw if ch.isalpha()]
    if len(letters) >= 6 and sum(ch.lower() in "aeiouаеёиоуыэюя" for ch in letters) == 0:
        score += 15
        factors.append("name_no_vowels")
    return min(score, 70), factors


def risk_band(score: int, face_control: dict[str, Any] | None = None) -> str:
    """Вернуть low/medium/high по порогам face_control."""
    cfg = {**DEFAULT_FACE_CONTROL, **(face_control or {})}
    try:
        medium = int(cfg.get("medium_threshold", 40))
    except (TypeError, ValueError):
        medium = 40
    try:
        high = int(cfg.get("high_threshold", 70))
    except (TypeError, ValueError):
        high = 70
    value = int(score)
    if value >= high:
        return "high"
    if value >= medium:
        return "medium"
    return "low"


@dataclass(slots=True)
class RiskAssessment:
    score: int
    factors: list[str] = field(default_factory=list)
    age_days: int = 0
    band: str = "low"
    external_checked: bool = False
    external_flagged: bool = False

    def __getitem__(self, key: str) -> Any:
        return getattr(self, key)


def _extract_user_fields(
    user: Any,
    *,
    user_id: str | int | None,
    username: str | None,
    name: str | None,
    is_premium: bool,
) -> tuple[str, str | None, str | None, bool]:
    if user is not None:
        if isinstance(user, dict):
            return (
                str(user.get("id", user_id if user_id is not None else "")),
                user.get("username", username),
                user.get("name", name),
                bool(user.get("is_premium", is_premium)),
            )
        return (
            str(getattr(user, "id", user_id if user_id is not None else "")),
            getattr(user, "username", username),
            getattr(user, "name", name),
            bool(getattr(user, "is_premium", is_premium)),
        )
    return str(user_id if user_id is not None else ""), username, name, bool(is_premium)


def assess_join_risk(
    user: Any = None,
    *,
    user_id: str | int | None = None,
    username: str | None = None,
    name: str | None = None,
    is_premium: bool = False,
    via_chat_folder_invite_link: bool = False,
    via_folder: bool | None = None,
    face_control: dict[str, Any] | None = None,
    external_checked: bool = False,
    external_flagged: bool = False,
    now: datetime | None = None,
) -> RiskAssessment:
    """Оценить риск вступления: возраст, username, premium, имя, folder-invite, репутация."""
    cfg = {**DEFAULT_FACE_CONTROL, **(face_control or {})}
    uid, uname, display_name, premium = _extract_user_fields(
        user, user_id=user_id, username=username, name=name, is_premium=is_premium
    )
    folder = via_chat_folder_invite_link if via_folder is None else bool(via_folder)
    moment = now or datetime.now(UTC)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    age_days = estimate_account_age_days(uid, now=moment)
    score = 0
    factors: list[str] = []

    if age_days < 1:
        score += 45
        factors.append("account_age_lt_1d")
    elif age_days < 7:
        score += 35
        factors.append("account_age_lt_7d")
    elif age_days < 30:
        score += 25
        factors.append("account_age_lt_30d")
    elif age_days < 90:
        score += 15
        factors.append("account_age_lt_90d")
    elif age_days < 365:
        score += 5
        factors.append("account_age_lt_365d")

    if folder:
        score += 70
        factors.append("via_chat_folder_invite_link")
        if bool(cfg.get("block_folder_invites", False)):
            score += 30
            factors.append("folder_invites_blocked")

    if not (uname or "").strip():
        score += 20
        factors.append("no_username")
    if not premium:
        score += 5
        factors.append("no_premium")

    name_score, name_factors = _name_pattern_details(display_name)
    if name_score:
        score += name_score
        factors.extend(name_factors)

    if external_flagged:
        score += 100
        factors.append("external_reputation_flagged")

    score = max(0, min(100, score))
    return RiskAssessment(
        score=score,
        factors=factors,
        age_days=age_days,
        band=risk_band(score, cfg),
        external_checked=bool(external_checked),
        external_flagged=bool(external_flagged),
    )


class AttrDict(dict):
    """dict с доступом к ключам как к атрибутам."""

    def __getattr__(self, item: str) -> Any:
        try:
            return self[item]
        except KeyError as exc:
            raise AttributeError(item) from exc


def is_allowed_reputation_url(url: str) -> bool:
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    if parsed.scheme != "https":
        return False
    if parsed.username or parsed.password:
        return False
    return parsed.hostname in ALLOWED_REPUTATION_HOSTS


def _provider_url(provider: str, user_id: str) -> tuple[str, str] | None:
    raw = str(provider or "").strip()
    if not raw:
        return None
    lowered = raw.lower()
    if lowered.startswith(("http://", "https://")):
        if not is_allowed_reputation_url(raw):
            return None
        host = urlsplit(raw).hostname or ""
        name = "cas" if host == "api.cas.chat" else "lols"
        return name, raw
    if lowered == "cas":
        url = f"https://api.cas.chat/v1/check/{quote(str(user_id))}"
        return ("cas", url) if is_allowed_reputation_url(url) else None
    if lowered == "lols":
        url = f"https://api.lols.bot/blacklist/?id={quote(str(user_id))}"
        return ("lols", url) if is_allowed_reputation_url(url) else None
    return None


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1", "yes", "y"}
    return False


def _parse_flagged(data: Any) -> bool:
    if isinstance(data, list):
        return any(_parse_flagged(item) for item in data)
    if not isinstance(data, dict):
        return False
    for key in ("offender", "blacklisted", "flagged"):
        if key in data and _truthy(data.get(key)):
            return True
    result = data.get("result")
    if isinstance(result, dict):
        for key in ("offender", "blacklisted", "true", "flagged"):
            if key in result and _truthy(result.get(key)):
                return True
    return bool("result" in data and _truthy(data.get("result")))


async def check_external_reputation(
    cache: Cache,
    user_id: str | int,
    providers: list[str] | tuple[str, ...] | None,
    lols_api_key: str | None = None,
) -> AttrDict:
    """Проверить репутацию во внешних сервисах. Fail-open, allowlist, кеш 24ч."""
    result = AttrDict(checked=False, flagged=False, providers={})
    uid = str(user_id)
    for provider in providers or []:
        provider_name = None
        url = None
        if isinstance(provider, str):
            mapped = _provider_url(provider, uid)
            if mapped is not None:
                provider_name, url = mapped
        if provider_name is None or url is None:
            result["providers"][str(provider)] = {"checked": False, "flagged": False}
            continue
        if provider_name == "lols" and not lols_api_key:
            result["providers"]["lols"] = {"checked": False, "flagged": False}
            continue
        cache_key = f"extrep:{provider_name}:{uid}"
        cached = await cache.get(cache_key)
        if isinstance(cached, dict) and "flagged" in cached:
            flagged = bool(cached.get("flagged"))
            result["checked"] = True
            result["flagged"] = bool(result["flagged"] or flagged)
            result["providers"][provider_name] = {
                "checked": True,
                "flagged": flagged,
                "cached": True,
            }
            continue
        breaker = get_circuit_breaker(
            provider_name,
            failure_threshold=EXTERNAL_BREAKER_FAILURE_THRESHOLD,
            recovery_timeout=EXTERNAL_BREAKER_RECOVERY_SECONDS,
        )
        if not breaker.allow_request():
            result["providers"][provider_name] = {
                "checked": False,
                "flagged": False,
                "circuit_open": True,
            }
            continue
        headers: dict[str, str] = {}
        if provider_name == "lols" and lols_api_key:
            headers["Authorization"] = f"Bearer {lols_api_key}"
            headers["X-API-Key"] = lols_api_key
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(EXTERNAL_TIMEOUT_SECONDS), follow_redirects=False
            ) as client:
                response = await client.get(url, headers=headers)
            if response.status_code != 200:
                breaker.record_failure()
                result["providers"][provider_name] = {"checked": False, "flagged": False}
                continue
            payload = response.json()
        except Exception:
            # Fail-open: любые ошибки/таймауты/невалидный JSON не ломают вход.
            breaker.record_failure()
            result["providers"][provider_name] = {"checked": False, "flagged": False}
            continue
        breaker.record_success()
        flagged = _parse_flagged(payload)
        with contextlib.suppress(Exception):
            await cache.set(cache_key, {"flagged": bool(flagged)}, EXTERNAL_CACHE_TTL_SECONDS)
        result["checked"] = True
        result["flagged"] = bool(result["flagged"] or flagged)
        result["providers"][provider_name] = {"checked": True, "flagged": flagged}
    return result
