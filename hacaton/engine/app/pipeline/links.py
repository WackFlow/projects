"""Извлечение и классификация ссылок."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum

from app.pipeline.normalize import has_obfuscation, normalize_link_text

SHORTENER_DOMAINS = frozenset(
    {
        "bit.ly",
        "buff.ly",
        "clck.ru",
        "clc.am",
        "cutt.ly",
        "dlvr.it",
        "goo.gl",
        "is.gd",
        "ow.ly",
        "qps.ru",
        "rebrand.ly",
        "s.id",
        "shorturl.at",
        "t.co",
        "tinyurl.com",
        "u.to",
        "vk.cc",
        "ya.cc",
    }
)
TELEGRAM_DOMAINS = ("t.me", "telegram.me", "telegram.dog")
RESERVED_TELEGRAM_PATHS = frozenset(
    {
        "addlist",
        "addstickers",
        "addtheme",
        "boost",
        "c",
        "contact",
        "invoice",
        "iv",
        "joinchat",
        "login",
        "proxy",
        "s",
        "setlanguage",
        "share",
        "socks",
    }
)
TRAILING_PUNCTUATION = ".,;:!?)]}>\"'"
URL_RE = re.compile(r"(?:https?://|www\.)[^\s<>\"'\[\]{}]+", re.IGNORECASE)
BARE_DOMAIN_RE = re.compile(
    r"(?<![\w@./-])(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,24}(?:/[^\s<>\"'\[\]{}]*)?",
    re.IGNORECASE,
)
UNICODE_DOMAIN_RE = re.compile(
    r"(?<![\w@./-])(?:[a-zа-яё0-9](?:[a-zа-яё0-9-]*[a-zа-яё0-9])?\.)+"
    r"(?:рф|рус|онлайн|сайт|бел|укр)(?:/[^\s<>\"'\[\]{}]*)?",
    re.IGNORECASE,
)
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
TG_INVITE_RE = re.compile(
    r"(?:https?://)?(?:t\.me|telegram\.me|telegram\.dog)/(?:\+|joinchat/)([A-Za-z0-9_-]+)",
    re.IGNORECASE,
)
TG_JOIN_RE = re.compile(r"tg://join\?invite=([A-Za-z0-9_-]+)", re.IGNORECASE)
TG_RESOLVE_RE = re.compile(r"tg://resolve\?domain=([A-Za-z0-9_]+)", re.IGNORECASE)
TG_PRIVATE_MESSAGE_RE = re.compile(
    r"(?:https?://)?(?:t\.me|telegram\.me|telegram\.dog)/c/(\d+)(?:/(\d+))?",
    re.IGNORECASE,
)
TG_PUBLIC_RE = re.compile(
    r"(?:https?://)?(?:t\.me|telegram\.me|telegram\.dog)/(?:s/)?([A-Za-z0-9_]{3,})(?:/(\d+))?",
    re.IGNORECASE,
)
IP_HOST_RE = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")
BARE_IP_RE = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])")


class LinkKind(str, Enum):
    INVITE = "invite"
    MENTION = "mention"
    MESSAGE_LINK = "message_link"
    URL = "url"
    EMAIL = "email"
    IP = "ip"


@dataclass(frozen=True, slots=True)
class Link:
    kind: LinkKind
    normalized: str
    domain: str | None = None
    username: str | None = None
    message_id: int | None = None
    invite_hash: str | None = None
    is_shortener: bool = False


@dataclass(frozen=True, slots=True)
class LinkExtraction:
    links: tuple[Link, ...]
    obfuscated: bool

    @property
    def kinds(self) -> frozenset[LinkKind]:
        return frozenset(link.kind for link in self.links)

    @property
    def urls(self) -> tuple[Link, ...]:
        return tuple(link for link in self.links if link.kind is LinkKind.URL)


def _trim(value: str) -> str:
    return value.rstrip(TRAILING_PUNCTUATION)


def _domain_of(url: str) -> str | None:
    host = url.split("://", 1)[-1].split("/", 1)[0].split("?", 1)[0]
    host = host.rsplit("@", 1)[-1].split(":", 1)[0].lower().removeprefix("www.")
    return host or None


def _telegram_links(text: str) -> list[Link]:
    found: list[Link] = []
    for match in TG_INVITE_RE.finditer(text):
        found.append(Link(LinkKind.INVITE, _trim(match.group(0)), invite_hash=match.group(1)))
    for match in TG_JOIN_RE.finditer(text):
        found.append(Link(LinkKind.INVITE, _trim(match.group(0)), invite_hash=match.group(1)))
    for match in TG_PRIVATE_MESSAGE_RE.finditer(text):
        found.append(
            Link(
                LinkKind.MESSAGE_LINK,
                _trim(match.group(0)).lower(),
                message_id=int(match.group(2)) if match.group(2) else None,
            )
        )
    for match in TG_RESOLVE_RE.finditer(text):
        found.append(
            Link(
                LinkKind.MENTION,
                _trim(match.group(0)).lower(),
                username=match.group(1).lower(),
            )
        )
    for match in TG_PUBLIC_RE.finditer(text):
        username = match.group(1).lower()
        if username in RESERVED_TELEGRAM_PATHS:
            continue
        message_id = int(match.group(2)) if match.group(2) else None
        found.append(
            Link(
                LinkKind.MESSAGE_LINK if message_id is not None else LinkKind.MENTION,
                _trim(match.group(0)).lower(),
                username=username,
                message_id=message_id,
            )
        )
    return found


def _other_links(url_text: str, bare_text: str) -> list[Link]:
    found: list[Link] = []
    for match in EMAIL_RE.finditer(bare_text):
        found.append(Link(LinkKind.EMAIL, _trim(match.group(0)).lower()))
    for match in URL_RE.finditer(url_text):
        url = _trim(match.group(0))
        domain = _domain_of(url)
        if domain is None:
            continue
        is_ip = bool(IP_HOST_RE.match(domain))
        found.append(
            Link(
                LinkKind.IP if is_ip else LinkKind.URL,
                url.lower(),
                domain=domain,
                is_shortener=domain in SHORTENER_DOMAINS,
            )
        )
    seen_domains = {link.domain for link in found if link.domain}
    for match in BARE_IP_RE.finditer(bare_text):
        url = match.group(0)
        if url in seen_domains:
            continue
        seen_domains.add(url)
        found.append(Link(LinkKind.IP, url, domain=url))
    for regex, source in ((BARE_DOMAIN_RE, bare_text), (UNICODE_DOMAIN_RE, bare_text)):
        for match in regex.finditer(source):
            url = _trim(match.group(0))
            domain = _domain_of(url)
            if domain is None or domain in seen_domains:
                continue
            if any(ch.isalpha() and not ch.isascii() for ch in domain):
                domain_ascii = punycode_host(domain)
                if domain_ascii is None:
                    continue
                # Punycode-домен сохраняем отдельно, чтобы детектор увидел не-ASCII.
                found.append(
                    Link(
                        LinkKind.URL,
                        url.lower(),
                        domain=domain,
                        is_shortener=False,
                    )
                )
                seen_domains.add(domain)
                continue
            seen_domains.add(domain)
            found.append(
                Link(
                    LinkKind.URL,
                    url.lower(),
                    domain=domain,
                    is_shortener=domain in SHORTENER_DOMAINS,
                )
            )
    return found


def extract_links(text: str, urls: tuple[str, ...] = ()) -> LinkExtraction:
    url_text = normalize_link_text(text, casefold=False, translit=True)
    if urls:
        url_text = f"{url_text} {' '.join(normalize_link_text(u, casefold=False) for u in urls)}"
    bare_text = normalize_link_text(text, casefold=False, translit=False)
    candidates = [*_telegram_links(url_text), *_other_links(url_text, bare_text)]

    def identity(link: Link) -> tuple[object, ...]:
        if link.kind is LinkKind.INVITE:
            return (link.kind, link.invite_hash)
        if link.kind is LinkKind.MENTION:
            return (link.kind, link.username)
        if link.kind is LinkKind.MESSAGE_LINK:
            return (link.kind, link.username, link.message_id)
        return (link.kind, link.normalized)

    unique: list[Link] = []
    seen: set[tuple[object, ...]] = set()
    for link in candidates:
        key = identity(link)
        if key in seen:
            continue
        seen.add(key)
        unique.append(link)
    return LinkExtraction(
        links=tuple(unique),
        obfuscated=has_obfuscation(text) or any(has_obfuscation(u) for u in urls),
    )


def punycode_host(host: str) -> str | None:
    """Вернуть punycode-вариант хоста, если в нём есть не-ASCII символы."""
    if host.isascii():
        return None
    try:
        return host.encode("idna").decode("ascii")
    except UnicodeError:
        return None


def domain_matches(domain: str, entries: frozenset[str]) -> bool:
    if not entries:
        return False
    suffix = domain.lower().removeprefix("www.").strip(".")
    while True:
        if suffix in entries:
            return True
        _, sep, rest = suffix.partition(".")
        if not sep:
            return False
        suffix = rest


def levenshtein(a: str, b: str, limit: int = 2) -> int:
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        best = i
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            val = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            cur.append(val)
            best = min(best, val)
        if best > limit:
            return best
        prev = cur
    return prev[-1]
