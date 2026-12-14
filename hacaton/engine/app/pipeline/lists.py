"""Списки ссылок: белый/чёрный списки доменов, каналов, инвайтов и брендов."""

from __future__ import annotations

import gzip
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from app.pipeline.links import Link, LinkKind, domain_matches

DATA_DIR = Path(__file__).resolve().parents[2] / "data"


@dataclass(frozen=True, slots=True)
class Brand:
    name: str
    official_domains: frozenset[str]
    aliases: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class LinkLists:
    allow_domains: frozenset[str] = frozenset()
    deny_domains: frozenset[str] = frozenset()
    allow_channels: frozenset[str] = frozenset()
    deny_channels: frozenset[str] = frozenset()
    deny_invites: frozenset[str] = frozenset()
    brands: tuple[Brand, ...] = ()
    deny_feed_domains: frozenset[str] = frozenset()

    def is_allowed_domain(self, domain: str) -> bool:
        return domain_matches(domain, self.allow_domains)

    def is_denied_domain(self, domain: str) -> bool:
        if self.is_allowed_domain(domain):
            return False
        return domain_matches(domain, self.deny_domains) or domain_matches(
            domain, self.deny_feed_domains
        )

    def is_denied_feed_domain(self, domain: str) -> bool:
        if self.is_allowed_domain(domain):
            return False
        return domain_matches(domain, self.deny_feed_domains)

    def is_allowed_link(self, link: Link) -> bool:
        if link.kind is LinkKind.INVITE:
            return False
        if link.username:
            return link.username.lower() in self.allow_channels
        if link.domain:
            return self.is_allowed_domain(link.domain)
        return False

    def is_denied_link(self, link: Link) -> bool:
        if link.kind is LinkKind.INVITE:
            return bool(link.invite_hash) and link.invite_hash in self.deny_invites
        if link.username:
            username = link.username.lower()
            if username in self.allow_channels:
                return False
            return username in self.deny_channels
        if link.domain:
            return self.is_denied_domain(link.domain)
        return False


def _read_lines(path: Path) -> list[str]:
    if not path.exists():
        return []
    if path.suffix == ".gz":
        # Стримовое чтение: фид может содержать сотни тысяч доменов.
        result: list[str] = []
        with gzip.open(path, "rt", encoding="utf-8", errors="ignore") as handle:
            for raw in handle:
                line = raw.strip()
                if line and not line.startswith("#"):
                    result.append(line)
        return result
    result = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        result.append(line)
    return result


def _norm(value: str) -> str:
    return value.strip().lower().removeprefix("www.").strip(".")


def load_brands(path: Path | None = None) -> tuple[Brand, ...]:
    brands: list[Brand] = []
    for line in _read_lines(path or DATA_DIR / "brands.txt"):
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 2:
            continue
        name = parts[0].lower()
        domains = frozenset(_norm(d) for d in parts[1].split(",") if d.strip())
        aliases = tuple(
            _norm(a) for a in (parts[2].split(",") if len(parts) > 2 else []) if a.strip()
        )
        brands.append(Brand(name=name, official_domains=domains, aliases=aliases))
    return tuple(brands)


@lru_cache(maxsize=4)
def load_link_lists(data_dir: str | None = None) -> LinkLists:
    base = Path(data_dir) if data_dir else DATA_DIR
    allow_channels = frozenset(_norm(x) for x in _read_lines(base / "channels_allow.txt"))
    deny_invites: set[str] = set()
    deny_channels_clean: set[str] = set()
    for line in _read_lines(base / "channels_deny.txt"):
        if line.lower().startswith("invite:"):
            deny_invites.add(line.split(":", 1)[1].strip().lower())
        else:
            deny_channels_clean.add(_norm(line))
    deny_domains = {_norm(x) for x in _read_lines(base / "links_deny.txt")}
    phishing_feed = base / "links_deny_phishing.txt.gz"
    if phishing_feed.exists():
        deny_domains.update(_norm(x) for x in _read_lines(phishing_feed))
    # Массовый внешний фид держим отдельным множеством: он участвует в детекции,
    # но эвристики (например, brand-lookalike) должны сохранять свой приоритет.
    phishing_feed_extra = base / "links_deny_phishing_extra.txt.gz"
    feed_domains = (
        frozenset(_norm(x) for x in _read_lines(phishing_feed_extra))
        if phishing_feed_extra.exists()
        else frozenset()
    )
    return LinkLists(
        allow_domains=frozenset(_norm(x) for x in _read_lines(base / "links_allow.txt")),
        deny_domains=frozenset(deny_domains),
        allow_channels=allow_channels,
        deny_channels=frozenset(deny_channels_clean),
        deny_invites=frozenset(deny_invites),
        brands=load_brands(base / "brands.txt"),
        deny_feed_domains=feed_domains,
    )
