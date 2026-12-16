"""Лексическое извлечение ссылок и защита от SSRF без сетевых запросов."""

from __future__ import annotations

import ipaddress
import re
import socket
from dataclasses import dataclass
from enum import Enum
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from app.pipeline.normalize import has_obfuscation, normalize_link_text

_DATA_DIR = Path(__file__).resolve().parents[2] / "data"
BUILTIN_SHORTENER_DOMAINS = frozenset(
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
        "v.gd",
        "rb.gy",
        "tiny.cc",
        "clck.me",
        "urlz.fr",
        "shrtco.de",
    }
)


@lru_cache(maxsize=1)
def load_shortener_domains() -> frozenset[str]:
    domains = set(BUILTIN_SHORTENER_DOMAINS)
    path = _DATA_DIR / "url_shorteners.txt"
    if path.exists():
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.strip().lower()
            if not line or line.startswith("#"):
                continue
            domain = line.removeprefix("www.").strip(".")
            if domain and "." in domain:
                domains.add(domain)
    return frozenset(domains)


SHORTENER_DOMAINS = load_shortener_domains()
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
        "startgroup",
    }
)
TRAILING_PUNCTUATION = ".,;:!?)]}>\"'»”’"
LABEL = r"[a-zа-яё0-9](?:[a-zа-яё0-9-]{0,61}[a-zа-яё0-9])?"
TLD = r"(?:[a-z]{2,24}|рф|рус|онлайн|сайт|бел|укр)"
URL_RE = re.compile(r"(?:https?://|www\.)[^\s<>\"'\[\]{}]+", re.IGNORECASE)
DOMAIN_RE = re.compile(
    rf"(?<![\w@./-])(?:{LABEL}\.)+{TLD}(?::\d{{1,5}})?(?:/[^\s<>\"'\[\]{{}}]*)?",
    re.IGNORECASE,
)
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
TG_INVITE_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me|telegram\.dog)/(?:\+|joinchat/)([A-Za-z0-9_-]+)",
    re.IGNORECASE,
)
TG_JOIN_RE = re.compile(r"tg://join\?invite=([A-Za-z0-9_-]+)", re.IGNORECASE)
TG_RESOLVE_RE = re.compile(r"tg://resolve\?domain=([A-Za-z0-9_]+)", re.IGNORECASE)
HANDLE_RE = re.compile(r"(?<![\w@./+-])@([A-Za-z][A-Za-z0-9_]{4,31})(?!\w|\.[\w-])")
TG_PRIVATE_MESSAGE_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me|telegram\.dog)/c/(\d+)(?:/(\d+))?",
    re.IGNORECASE,
)
TG_PUBLIC_RE = re.compile(
    r"(?:https?://)?(?:www\.)?(?:t\.me|telegram\.me|telegram\.dog)/(?:s/)?([A-Za-z0-9_]{3,})(?:/(\d+))?",
    re.IGNORECASE,
)
BARE_IP_RE = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])")
DEFANG_LINK_RE = re.compile(
    r"(?i)(?:hxxp|\[\.\]|\(\.\)|\{\.\}|\[dot\]|\(dot\)|\{dot\}|точка|[。｡．])"
)
PRIVATE_HOSTNAMES = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "ip6-localhost",
        "ip6-loopback",
        "metadata",
        "metadata.google.internal",
        "instance-data",
    }
)
PRIVATE_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa", ".localdomain", ".lan")
ALLOWED_OUTBOUND_SCHEMES = frozenset({"http", "https"})
ALLOWED_OUTBOUND_PORTS = frozenset({80, 443})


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
    unicode_domain: str | None = None
    is_punycode: bool = False
    has_userinfo: bool = False
    userinfo: str | None = None
    is_private_ip: bool = False
    scheme: str | None = None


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


@dataclass(frozen=True, slots=True)
class ParsedUrl:
    scheme: str
    host: str
    port: int | None
    userinfo: str | None
    path: str


def _trim(value: str) -> str:
    return value.rstrip(TRAILING_PUNCTUATION)


def _clean_host(host: str) -> str:
    value = host.strip().lower().rstrip(".")
    return value.removeprefix("www.")


def parse_url(value: str) -> ParsedUrl | None:
    raw = value.strip()
    if not raw:
        return None
    candidate = raw if "://" in raw else f"https://{raw}"
    try:
        split = urlsplit(candidate)
    except ValueError:
        return None
    scheme = (split.scheme or "").lower()
    if not scheme:
        return None
    try:
        hostname = split.hostname
        port = split.port
    except ValueError:
        return None
    if not hostname:
        return None
    host = _clean_host(hostname)
    if not host:
        return None
    netloc = split.netloc
    userinfo = split.username or (netloc.rsplit("@", 1)[0] if "@" in netloc else None)
    return ParsedUrl(
        scheme=scheme,
        host=host,
        port=port,
        userinfo=userinfo,
        path=split.path or "",
    )


def _ip_is_private(value: str) -> bool:
    try:
        ip = ipaddress.ip_address(value)
    except ValueError:
        return False
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def _valid_ipv4(value: str) -> str | None:
    parts = value.split(".")
    if len(parts) != 4:
        return None
    if any(not part.isdigit() for part in parts):
        return None
    octets = [int(part) for part in parts]
    if any(octet < 0 or octet > 255 for octet in octets):
        return None
    return ".".join(str(octet) for octet in octets)


def _make_http_link(url: str) -> Link | None:
    parsed = parse_url(url)
    if parsed is None:
        return None
    host = parsed.host
    unicode_host = decode_punycode_host(host) or host
    is_puny = is_punycode_domain(host)
    is_ip = _valid_ipv4(host) is not None or _looks_like_ipv6(host)
    if is_ip:
        canonical_ip = _valid_ipv4(host) or host
        return Link(
            LinkKind.IP,
            url.lower(),
            domain=canonical_ip,
            is_shortener=False,
            unicode_domain=unicode_host,
            is_punycode=is_puny,
            has_userinfo=bool(parsed.userinfo),
            userinfo=parsed.userinfo,
            is_private_ip=_ip_is_private(canonical_ip),
            scheme=parsed.scheme,
        )
    domain = _clean_host(unicode_host)
    ascii_domain = punycode_host(domain) or domain
    return Link(
        LinkKind.URL,
        url.lower(),
        domain=domain,
        is_shortener=ascii_domain in SHORTENER_DOMAINS or domain in SHORTENER_DOMAINS,
        unicode_domain=unicode_host,
        is_punycode=is_puny,
        has_userinfo=bool(parsed.userinfo),
        userinfo=parsed.userinfo,
        scheme=parsed.scheme,
    )


def _looks_like_ipv6(host: str) -> bool:
    try:
        return isinstance(ipaddress.ip_address(host), ipaddress.IPv6Address)
    except ValueError:
        return False


def _telegram_links(text: str) -> list[Link]:
    found: list[Link] = []
    for match in TG_INVITE_RE.finditer(text):
        found.append(
            Link(
                LinkKind.INVITE,
                _trim(match.group(0)).lower(),
                invite_hash=match.group(1),
            )
        )
    for match in TG_JOIN_RE.finditer(text):
        found.append(
            Link(
                LinkKind.INVITE,
                _trim(match.group(0)).lower(),
                invite_hash=match.group(1),
            )
        )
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
    for match in HANDLE_RE.finditer(text):
        found.append(Link(LinkKind.MENTION, match.group().lower(), username=match[1].lower()))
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


def _other_links(text: str) -> list[Link]:
    found: list[Link] = []
    for match in EMAIL_RE.finditer(text):
        found.append(Link(LinkKind.EMAIL, _trim(match.group(0)).lower()))
    seen_domains: set[str] = set()
    for match in URL_RE.finditer(text):
        url = _trim(match.group(0))
        link = _make_http_link(url)
        if link is None:
            continue
        found.append(link)
        if link.domain:
            seen_domains.add(link.domain)
            if link.unicode_domain:
                seen_domains.add(link.unicode_domain)
    for match in BARE_IP_RE.finditer(text):
        url = match.group(0)
        canonical = _valid_ipv4(url)
        if canonical is None or canonical in seen_domains:
            continue
        seen_domains.add(canonical)
        found.append(
            Link(
                LinkKind.IP,
                url.lower(),
                domain=canonical,
                is_private_ip=_ip_is_private(canonical),
            )
        )
    for match in DOMAIN_RE.finditer(text):
        url = _trim(match.group(0))
        link = _make_http_link(f"https://{url}")
        if link is None or link.kind is LinkKind.IP:
            continue
        if link.domain in seen_domains or (
            link.unicode_domain and link.unicode_domain in seen_domains
        ):
            continue
        if link.domain:
            seen_domains.add(link.domain)
        if link.unicode_domain:
            seen_domains.add(link.unicode_domain)
        found.append(
            Link(
                LinkKind.URL,
                url.lower(),
                domain=link.domain,
                is_shortener=link.is_shortener,
                unicode_domain=link.unicode_domain,
                is_punycode=link.is_punycode,
                has_userinfo=link.has_userinfo,
                userinfo=link.userinfo,
                scheme=link.scheme,
            )
        )
    return found


def _identity(link: Link) -> tuple[object, ...]:
    if link.kind is LinkKind.INVITE:
        return (link.kind, link.invite_hash)
    if link.kind is LinkKind.MENTION:
        return (link.kind, link.username)
    if link.kind is LinkKind.MESSAGE_LINK:
        return (link.kind, link.username, link.message_id)
    return (link.kind, link.domain, link.normalized)


def extract_links(text: str, urls: tuple[str, ...] = ()) -> LinkExtraction:
    raw_parts = [text, *urls]
    normalized_parts: list[str] = []
    for part in raw_parts:
        if part:
            normalized_parts.append(normalize_link_text(part, casefold=False, translit=False))
    combined = " ".join(normalized_parts)
    candidates = [*_telegram_links(combined), *_other_links(combined)]
    unique: list[Link] = []
    seen: set[tuple[object, ...]] = set()
    for link in candidates:
        key = _identity(link)
        if key in seen:
            continue
        seen.add(key)
        unique.append(link)
    obfuscated = any(
        has_obfuscation(part) or bool(DEFANG_LINK_RE.search(part)) for part in raw_parts if part
    )
    return LinkExtraction(links=tuple(unique), obfuscated=obfuscated)


def punycode_host(host: str) -> str | None:
    if host.isascii():
        return None
    try:
        return host.encode("idna").decode("ascii")
    except UnicodeError:
        return None


def decode_punycode_host(host: str) -> str | None:
    value = host.strip().lower().rstrip(".")
    if not value or not value.isascii():
        return None
    if not any(label.startswith("xn--") for label in value.split(".")):
        return None
    try:
        return value.encode("ascii").decode("idna")
    except UnicodeError:
        return None


def is_punycode_domain(host: str) -> bool:
    return any(label.startswith("xn--") for label in host.lower().strip(".").split("."))


def domain_matches(domain: str, entries: frozenset[str]) -> bool:
    if not entries:
        return False
    suffix = domain.lower().removeprefix("www.").strip(".")
    while suffix:
        if suffix in entries:
            return True
        _, sep, rest = suffix.partition(".")
        if not sep:
            return False
        suffix = rest
    return False


def levenshtein(a: str, b: str, limit: int = 2) -> int:
    if a == b:
        return 0
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    if len(a) > len(b):
        a, b = b, a
    previous = list(range(len(a) + 1))
    for j, cb in enumerate(b, 1):
        current = [j]
        row_min = j
        for i, ca in enumerate(a, 1):
            cost = 0 if ca == cb else 1
            value = min(previous[i] + 1, current[i - 1] + 1, previous[i - 1] + cost)
            current.append(value)
            if value < row_min:
                row_min = value
        if row_min > limit:
            return limit + 1
        previous = current
    return previous[-1]


class UnsafeUrlError(ValueError):
    pass


def _literal_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    candidate = host.strip("[]")
    try:
        return ipaddress.ip_address(candidate)
    except ValueError:
        pass
    if candidate.isdigit():
        value = int(candidate)
        if 0 <= value <= 0xFFFFFFFF:
            return ipaddress.IPv4Address(value)
    if candidate.startswith(("0x", "0X")):
        try:
            value = int(candidate, 16)
        except ValueError:
            return None
        if 0 <= value <= 0xFFFFFFFF:
            return ipaddress.IPv4Address(value)
    return None


def _ip_is_public(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def assert_safe_outbound_url(url: str, *, resolve_dns: bool = True) -> str:
    """Проверить URL перед любым исходящим запросом (защита от SSRF)."""
    parsed = parse_url(url)
    if parsed is None:
        raise UnsafeUrlError("некорректный URL")
    if parsed.scheme not in ALLOWED_OUTBOUND_SCHEMES:
        raise UnsafeUrlError("разрешены только http/https")
    if parsed.userinfo:
        raise UnsafeUrlError("URL с учётными данными запрещён")
    if parsed.port is not None and parsed.port not in ALLOWED_OUTBOUND_PORTS:
        raise UnsafeUrlError("порт запрещён")
    host = parsed.host.rstrip(".")
    if not host:
        raise UnsafeUrlError("пустой хост")
    if host in PRIVATE_HOSTNAMES or any(host.endswith(suffix) for suffix in PRIVATE_SUFFIXES):
        raise UnsafeUrlError("локальный хост запрещён")
    literal = _literal_ip(host)
    if literal is not None:
        if not _ip_is_public(literal):
            raise UnsafeUrlError("внутренний IP запрещён")
        return parsed.scheme + "://" + host
    if "." not in host:
        raise UnsafeUrlError("односложный хост запрещён")
    ascii_host = punycode_host(host) or host
    if not re.fullmatch(r"[a-z0-9.-]+", ascii_host):
        raise UnsafeUrlError("некорректное имя хоста")
    if any(label.startswith("xn--") for label in ascii_host.split(".")):
        decoded = decode_punycode_host(ascii_host)
        if decoded is None:
            raise UnsafeUrlError("некорректный punycode")
    if resolve_dns:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        try:
            infos = socket.getaddrinfo(ascii_host, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise UnsafeUrlError("не удалось разрешить хост") from exc
        if not infos:
            raise UnsafeUrlError("хост не разрешился")
        for info in infos:
            sockaddr = info[4]
            address = str(sockaddr[0])
            try:
                ip = ipaddress.ip_address(address.split("%", 1)[0])
            except ValueError as exc:
                raise UnsafeUrlError("некорректный адрес хоста") from exc
            if not _ip_is_public(ip):
                raise UnsafeUrlError("хост разрешается во внутренний IP")
    return f"{parsed.scheme}://{ascii_host}"
