"""Детектор опасных ссылок: deny-список, двойники брендов, сокращатели, обфускация."""

from __future__ import annotations

from app.pipeline.base import Category, Finding, Severity, score_to_severity
from app.pipeline.links import (
    Link,
    LinkKind,
    domain_matches,
    extract_links,
    levenshtein,
    punycode_host,
)
from app.pipeline.lists import LinkLists, load_link_lists
from app.pipeline.normalize import normalize_link_text, normalize_text


def _finding(
    rule_id: str,
    title: str,
    score: int,
    explain: str,
    evidence: str | None = None,
    category: Category = Category.PHISHING,
) -> Finding:
    return Finding(
        rule_id=rule_id,
        title=title,
        category=category,
        severity=score_to_severity(score),
        score=score,
        detector="links",
        explain=explain,
        evidence=evidence,
    )


def _brand_in_domain(brand_name: str, domain: str, official: frozenset[str]) -> bool:
    if any(domain_matches(domain, frozenset({d})) for d in official):
        return False
    labels = domain.split(".")
    main = ".".join(labels[:-1]) if len(labels) > 1 else domain
    compact = main.replace("-", "").replace(".", "")
    name = brand_name
    if len(name) < 2:
        return False
    if name in compact:
        return True
    return any(
        levenshtein(name, token, limit=1) <= 1
        for token in labels[:-1]
        if len(token) >= 4 and abs(len(token) - len(name)) <= 1
    )


def _matches_brand_text(text_normalized: str, links: LinkLists) -> list[str]:
    matched: list[str] = []
    for brand in links.brands:
        tokens = [brand.name, *brand.aliases]
        for token in tokens:
            token_norm = normalize_text(token)
            if len(token_norm) >= 4 and token_norm in text_normalized:
                matched.append(brand.name)
                break
    return matched


def detect_links(
    text: str,
    urls: tuple[str, ...] = (),
    *,
    lists: LinkLists | None = None,
    extra_deny_domains: frozenset[str] = frozenset(),
    extra_deny_channels: frozenset[str] = frozenset(),
) -> list[Finding]:
    link_lists = lists or load_link_lists()
    extraction = extract_links(text, urls)
    findings: list[Finding] = []
    seen_rules: set[tuple[str, str]] = set()

    def add(finding: Finding, key: str) -> None:
        if (finding.rule_id, key) in seen_rules:
            return
        seen_rules.add((finding.rule_id, key))
        findings.append(finding)

    text_normalized = normalize_text(text)
    brands_in_text = _matches_brand_text(text_normalized, link_lists)

    if extraction.obfuscated and extraction.links:
        add(
            _finding(
                "link_obfuscated",
                "Обфусцированная ссылка",
                62,
                "Ссылка замаскирована: пробелы, скобки, leet или смешение алфавитов.",
            ),
            "obfuscated",
        )

    found_url = False
    for link in extraction.links:
        if link_lists.is_allowed_link(link):
            continue

        if link.kind is LinkKind.INVITE:
            add(
                _finding(
                    "link_telegram_invite",
                    "Инвайт-ссылка в Telegram",
                    58,
                    "Приватный инвайт в сторонний чат/канал — частый признак вербовки или скама.",
                    link.normalized,
                ),
                link.invite_hash or link.normalized,
            )
            continue

        if link.kind is LinkKind.MENTION:
            username = (link.username or "").lower()
            if username in link_lists.deny_channels or username in extra_deny_channels:
                add(
                    _finding(
                        "link_deny_channel",
                        "Ссылка на запрещённый канал",
                        90,
                        "Канал находится в чёрном списке.",
                        link.normalized,
                    ),
                    username,
                )
            continue

        if link.kind is LinkKind.MESSAGE_LINK:
            continue

        if link.kind is LinkKind.EMAIL:
            continue

        if link.kind is LinkKind.IP:
            add(
                _finding(
                    "link_ip_address",
                    "Ссылка по IP-адресу",
                    55,
                    "Ссылки на сырой IP-адрес часто используются для фишинга.",
                    link.normalized,
                ),
                link.normalized,
            )
            continue

        if link.kind is not LinkKind.URL or not link.domain:
            continue
        found_url = True
        domain = link.domain.lower().removeprefix("www.")
        puny = punycode_host(domain)
        if puny is not None:
            add(
                _finding(
                    "link_punycode",
                    "Домен с punycode/не-ASCII символами",
                    68,
                    "Домен содержит не-ASCII символы и может имитировать другой сайт.",
                    link.normalized,
                ),
                domain,
            )
            continue

        if link_lists.is_denied_domain(domain) or domain_matches(domain, extra_deny_domains):
            add(
                _finding(
                    "link_deny_domain",
                    "Домен в чёрном списке",
                    95,
                    "Домен находится в глобальном или локальном чёрном списке.",
                    domain,
                ),
                domain,
            )
            continue

        if link.is_shortener:
            add(
                _finding(
                    "link_shortener",
                    "Сокращённая ссылка",
                    46,
                    "Сокращатель скрывает реальный адрес перехода.",
                    link.normalized,
                ),
                domain,
            )
            continue

        lookalike = False
        for brand in link_lists.brands:
            if _brand_in_domain(brand.name, domain, brand.official_domains):
                add(
                    _finding(
                        "link_brand_lookalike",
                        f"Домен-двойник бренда «{brand.name}»",
                        92,
                        f"Домен {domain} имитирует официальный домен бренда {brand.name}.",
                        link.normalized,
                    ),
                    f"{brand.name}:{domain}",
                )
                lookalike = True
                break
        if lookalike:
            continue

        if brands_in_text:
            add(
                _finding(
                    "link_brand_with_external_domain",
                    "Ссылка на сторонний домен рядом с упоминанием бренда",
                    72,
                    (
                        "В сообщении упомянут бренд/госуслуги, но ссылка ведёт на "
                        "неофициальный домен."
                    ),
                    link.normalized,
                ),
                domain,
            )

        if _suspicious_host(domain):
            add(
                _finding(
                    "link_suspicious_host",
                    "Подозрительный домен",
                    58,
                    "Домен использует типичные для фишинга зоны или шаблоны.",
                    domain,
                ),
                domain,
            )

    if extraction.obfuscated and not found_url and not extraction.links:
        add(
            _finding(
                "text_obfuscated",
                "Обфускация текста",
                45,
                "В тексте используются приёмы обхода фильтров (разрядка, leet, невидимые символы).",
            ),
            "text",
        )
    _ = normalize_link_text
    _ = Link
    _ = Severity
    return findings


SUSPICIOUS_TLDS = frozenset(
    {
        "xyz",
        "top",
        "club",
        "online",
        "click",
        "site",
        "shop",
        "live",
        "icu",
        "buzz",
        "monster",
        "rest",
        "fun",
        "sbs",
        "cfd",
        "cyou",
        "cam",
        "lol",
        "support",
        "help",
    }
)


def _suspicious_host(domain: str) -> bool:
    tld = domain.rsplit(".", 1)[-1]
    if tld in SUSPICIOUS_TLDS:
        return True
    if domain.count("-") >= 3:
        return True
    return bool(
        any(
            word in domain
            for word in (
                "login",
                "verify",
                "podtverdit",
                "oplata",
                "pay",
                "bonus",
                "gift",
                "vyigrysh",
                "vhod",
                "vxod",
                "security",
                "secure",
                "akkaunt",
                "account",
            )
        )
    )
