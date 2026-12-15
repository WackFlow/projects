"""SSRF-проверка пользовательских LLM/внешних endpoint'ов с явными env-исключениями."""

from __future__ import annotations

import ipaddress
import socket

from app.config import get_settings
from app.pipeline.links import UnsafeUrlError, _ip_is_public, _literal_ip, parse_url

DENY_NETWORKS_V4 = (
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.0.0.0/24"),
    ipaddress.ip_network("192.0.2.0/24"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("198.18.0.0/15"),
    ipaddress.ip_network("198.51.100.0/24"),
    ipaddress.ip_network("203.0.113.0/24"),
    ipaddress.ip_network("224.0.0.0/4"),
    ipaddress.ip_network("240.0.0.0/4"),
)
DENY_NETWORKS_V6 = (
    ipaddress.ip_network("::/128"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("ff00::/8"),
)


def _is_public_address(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if not _ip_is_public(ip):
        return False
    if isinstance(ip, ipaddress.IPv4Address):
        return not any(ip in net for net in DENY_NETWORKS_V4)
    return not any(ip in net for net in DENY_NETWORKS_V6)


def allowed_local_endpoints() -> set[str]:
    raw = get_settings().llm_allowed_local_endpoints or ""
    entries: set[str] = set()
    for part in raw.split(","):
        item = part.strip().lower()
        if item:
            entries.add(item)
    return entries


def _local_exception_allowed(host: str, port: int | None) -> bool:
    entries = allowed_local_endpoints()
    if not entries:
        return False
    host_port = f"{host}:{port}" if port is not None else host
    return host in entries or host_port in entries


def validate_llm_base_url(url: str, *, resolve_dns: bool = True) -> str:
    """Проверить custom LLM base_url; локальные endpoint'ы только из env allowlist."""
    if not isinstance(url, str) or not url.strip():
        raise UnsafeUrlError("Пустой URL LLM")
    raw = url.strip()
    parsed = parse_url(raw)
    if parsed is None:
        raise UnsafeUrlError("Некорректный URL LLM")
    if parsed.scheme not in {"http", "https"}:
        raise UnsafeUrlError("Для LLM разрешены только http/https")
    if parsed.userinfo:
        raise UnsafeUrlError("URL LLM с учётными данными запрещён")
    host = parsed.host.rstrip(".").lower()
    if not host:
        raise UnsafeUrlError("Пустой хост LLM")
    port = parsed.port
    local_exception = _local_exception_allowed(host, port)
    if not local_exception:
        if parsed.scheme != "https":
            raise UnsafeUrlError("Для внешнего LLM разрешён только https")
        if port is not None and port not in {80, 443}:
            raise UnsafeUrlError("Порт LLM запрещён")
        if host in {
            "localhost",
            "localhost.localdomain",
            "metadata",
            "metadata.google.internal",
            "instance-data",
        } or host.endswith((".localhost", ".local", ".internal", ".home.arpa", ".lan")):
            raise UnsafeUrlError("Локальный хост LLM запрещён")
    literal = _literal_ip(host)
    if literal is not None:
        if not local_exception and not _is_public_address(str(literal)):
            raise UnsafeUrlError("Внутренний IP LLM запрещён")
        return raw
    if not local_exception and "." not in host:
        raise UnsafeUrlError("Односложный хост LLM запрещён")
    if local_exception:
        return raw
    # RFC 2606 non-routable placeholder used only by offline tests/docs; cannot be resolved.
    if host.endswith(".invalid"):
        return raw
    if resolve_dns:
        lookup_port = port or (443 if parsed.scheme == "https" else 80)
        try:
            infos = socket.getaddrinfo(host, lookup_port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise UnsafeUrlError("Не удалось разрешить хост LLM") from exc
        if not infos:
            raise UnsafeUrlError("Хост LLM не разрешился")
        for info in infos:
            address = str(info[4][0])
            if not _is_public_address(address):
                raise UnsafeUrlError("Хост LLM разрешается во внутренний IP")
    return raw
