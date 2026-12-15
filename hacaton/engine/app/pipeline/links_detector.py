"""Детектор опасных ссылок и доменов без сетевых запросов."""

from __future__ import annotations

import re
from typing import Any

from app.pipeline.base import Category, Finding, score_to_severity
from app.pipeline.links import (
    Link,
    LinkKind,
    domain_matches,
    extract_links,
    is_punycode_domain,
    levenshtein,
    punycode_host,
)
from app.pipeline.lists import LinkLists, load_link_lists
from app.pipeline.normalize import latin_skeleton, normalize_text
from app.pipeline.rules import analyze_context, context_multiplier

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
        "info",
        "pro",
        "space",
        "website",
        "store",
        "link",
        "zip",
        "mov",
        "gq",
        "tk",
        "ml",
        "cf",
        "ga",
        "work",
        "life",
        "world",
        "today",
        "email",
        "tech",
    }
)
SUSPICIOUS_HOST_WORDS = (
    "login",
    "signin",
    "verify",
    "verification",
    "podtverdit",
    "podtverzhdenie",
    "proverka",
    "bezopasnost",
    "sluzhba",
    "oplata",
    "oplatit",
    "platezh",
    "pay",
    "payment",
    "bill",
    "invoice",
    "refund",
    "tax",
    "fine",
    "fee",
    "delivery",
    "parcel",
    "bonus",
    "gift",
    "prize",
    "promo",
    "vyigrysh",
    "vozvrat",
    "vyplata",
    "kompensaciya",
    "posylka",
    "dostavka",
    "shtraf",
    "nalog",
    "vhod",
    "vxod",
    "enter",
    "security",
    "secure",
    "akkaunt",
    "account",
    "recover",
    "recovery",
    "restore",
    "unlock",
    "confirm",
    "support",
    "help",
    "update",
    "wallet",
    "kredit",
    "credit",
    "online",
    "official",
    "gos",
    "gosuslugi",
    "sber",
    "sberbank",
    "tinkoff",
    "tbank",
    "vtb",
    "alfa",
    "bank",
    "nalog",
    "mvd",
    "mos",
    "mail",
    "yandex",
    "ozon",
    "wb",
    "wildberries",
    "avito",
    "telegram",
    "whatsapp",
    "vk",
    "steam",
    "discord",
    "claim",
    "win",
)
SENSITIVE_PATH_RE = re.compile(
    r"(?:login|signin|sign-in|verify|verification|confirm|secure|account|update|restore|"
    r"recover|unlock|wallet|payment|pay|bill|invoice|refund|bonus|prize|claim|"
    r"oplata|podtverdit|proverka|vozvrat|vyplata|kompensaciya|shtraf|nalog|posylka|"
    r"dostavka|gosuslugi|sberbank|bank|auth|oauth|token)",
    re.IGNORECASE,
)
STRONG_LINK_CONTEXT_RE = re.compile(
    r"подтверд|восстанов|разблок|верифиц|проверь|проверьте|обнов|войд|войти|"
    r"введи|введите|сообщ|отправ|перейд|перейти|оплат|оплачен|получ|забер|"
    r"компенсац|выплат|верн|блокир|заблок|срочно|немедлен|доступ|аккаунт|"
    r"код|парол|карт|данн|документ",
    re.IGNORECASE,
)


def _apply_context(finding: Finding, factor: float) -> Finding:
    if factor >= 1.0:
        return finding
    score = max(1, round(finding.score * factor))
    return Finding(
        rule_id=finding.rule_id,
        title=finding.title,
        category=finding.category,
        severity=score_to_severity(score),
        score=score,
        detector=finding.detector,
        explain=finding.explain,
        evidence=finding.evidence,
        force_action=finding.force_action,
        sensitive=finding.sensitive,
        context="warning" if factor < 0.75 else finding.context,
    )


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


def _brand_keys(brand_name: str, aliases: tuple[str, ...]) -> tuple[str, ...]:
    keys = {brand_name.lower()}
    for alias in aliases:
        token = alias.lower().strip()
        if 3 <= len(token) <= 32 and token.isascii() and token.replace("-", "").isalnum():
            keys.add(token)
    return tuple(sorted(keys, key=len, reverse=True))


def _matches_brand_text(text_normalized: str, links: LinkLists) -> list[str]:
    matched: list[str] = []
    tokens = {token for token in re.findall(r"[a-zа-я0-9]+", text_normalized) if len(token) >= 4}
    for brand in links.brands:
        candidates = [brand.name, *brand.aliases]
        for candidate in candidates:
            key = normalize_text(candidate)
            if len(key) < 4:
                continue
            key_tokens = re.findall(r"[a-zа-я0-9]+", key)
            if len(key_tokens) != 1:
                if key in text_normalized:
                    matched.append(brand.name)
                    break
                continue
            single = key_tokens[0]
            if len(single) <= 5:
                if single in tokens:
                    matched.append(brand.name)
                    break
                continue
            stem = single[: max(4, len(single) - 2)]
            if any(token.startswith(stem) for token in tokens):
                matched.append(brand.name)
                break
    return matched


def _is_official_domain(domain: str, official: frozenset[str]) -> bool:
    skeleton = latin_skeleton(domain)
    for item in official:
        norm = item.lower().removeprefix("www.").strip(".")
        if domain_matches(domain, frozenset({norm})):
            return True
        if domain_matches(skeleton, frozenset({latin_skeleton(norm)})):
            return True
    return False


def _brand_lookalike(
    domain: str, brand_name: str, official: frozenset[str], aliases: tuple[str, ...]
) -> bool:
    if len(domain) < 4 or len(domain) > 253:
        return False
    if _is_official_domain(domain, official):
        return False
    keys = _brand_keys(brand_name, aliases)
    if not keys:
        return False
    skeleton_variants = {
        latin_skeleton(domain),
        latin_skeleton(domain, deleet=True),
    }
    for skeleton in skeleton_variants:
        labels = [label for label in skeleton.split(".") if label]
        if len(labels) < 2:
            continue
        core_labels = labels[:-1]
        if not core_labels:
            continue
        compact = "".join(core_labels).replace("-", "")
        for key in keys:
            key_len = len(key)
            if key_len < 2:
                continue
            if key_len == 2:
                if any(label == key or label.startswith(key + "-") for label in core_labels):
                    return True
                continue
            if key_len >= 4 and key in compact:
                return True
            if any(label == key for label in core_labels):
                return True
            for label in core_labels:
                parts = [part for part in label.split("-") if part]
                for part in parts:
                    if len(part) < 3:
                        continue
                    if part == key:
                        return True
                    if key_len < 4 or len(part) < 4:
                        continue
                    limit = 1 if key_len < 7 else 2
                    if abs(len(part) - key_len) <= limit and levenshtein(part, key, limit) <= limit:
                        return True
    return False


def _suspicious_host(domain: str) -> bool:
    skeleton = latin_skeleton(domain, deleet=True)
    tld = skeleton.rsplit(".", 1)[-1]
    if tld in SUSPICIOUS_TLDS:
        return True
    if skeleton.count("-") >= 3:
        return True
    if len(skeleton) >= 40:
        return True
    return any(word in skeleton for word in SUSPICIOUS_HOST_WORDS)


def _brand_in_username(username: str, links: LinkLists) -> str | None:
    normalized = username.lower().replace("_", "-")
    skeleton = latin_skeleton(normalized, deleet=True)
    for brand in links.brands:
        if len(brand.name) < 4:
            continue
        if brand.name in skeleton and normalized not in links.allow_channels:
            return brand.name
    return None


def detect_links(
    text: str,
    urls: tuple[str, ...] = (),
    *,
    lists: LinkLists | None = None,
    extra_deny_domains: frozenset[str] = frozenset(),
    extra_deny_channels: frozenset[str] = frozenset(),
    extra_deny_invites: frozenset[str] = frozenset(),
    link_policy: dict[str, Any] | None = None,
) -> list[Finding]:
    link_lists = lists or load_link_lists()
    policy = link_policy or {}
    allow_invites = bool(policy.get("allow_invites", False))
    deny_shorteners = bool(policy.get("deny_shorteners", True))
    extraction = extract_links(text, urls)
    context = analyze_context(text)
    factor = context_multiplier(context, "links", Category.PHISHING)
    findings: list[Finding] = []
    seen_rules: set[tuple[str, str]] = set()

    def add(finding: Finding, key: str) -> None:
        if (finding.rule_id, key) in seen_rules:
            return
        seen_rules.add((finding.rule_id, key))
        findings.append(_apply_context(finding, factor))

    text_normalized = normalize_text(text)
    brands_in_text = _matches_brand_text(text_normalized, link_lists)
    strong_context = bool(STRONG_LINK_CONTEXT_RE.search(text_normalized))
    found_url = False

    if extraction.obfuscated and any(
        link.kind in {LinkKind.URL, LinkKind.IP, LinkKind.INVITE} for link in extraction.links
    ):
        add(
            _finding(
                "link_obfuscated",
                "Обфусцированная ссылка",
                62,
                "Ссылка замаскирована: пробелы, скобки, leet, defang или смешение алфавитов.",
            ),
            "obfuscated",
        )

    for link in extraction.links:
        if link_lists.is_allowed_link(link):
            continue

        if link.kind is LinkKind.INVITE:
            invite_hash = (link.invite_hash or "").lower()
            denied_invites = {item.lower() for item in link_lists.deny_invites}
            if invite_hash and (
                invite_hash in denied_invites
                or invite_hash in {i.lower() for i in extra_deny_invites}
            ):
                add(
                    _finding(
                        "link_deny_invite",
                        "Запрещённый инвайт Telegram",
                        96,
                        "Инвайт-ссылка находится в чёрном списке.",
                        link.normalized,
                    ),
                    invite_hash,
                )
            elif not allow_invites:
                add(
                    _finding(
                        "link_telegram_invite",
                        "Инвайт-ссылка в Telegram",
                        58,
                        "Приватный инвайт в сторонний чат/канал — частый признак вербовки или скама.",
                        link.normalized,
                    ),
                    invite_hash or link.normalized,
                )
            continue

        if link.kind is LinkKind.MENTION:
            username = (link.username or "").lower()
            if username in link_lists.deny_channels or username in extra_deny_channels:
                add(
                    _finding(
                        "link_deny_channel",
                        "Ссылка на запрещённый канал",
                        92,
                        "Канал находится в чёрном списке.",
                        link.normalized,
                    ),
                    username,
                )
            else:
                brand_name = _brand_in_username(username, link_lists)
                if brand_name:
                    add(
                        _finding(
                            "link_brand_channel",
                            f"Канал с именем бренда «{brand_name}»",
                            70,
                            "Имя Telegram-канала имитирует бренд или официальный сервис.",
                            link.normalized,
                        ),
                        f"{brand_name}:{username}",
                    )
            continue

        if link.kind in {LinkKind.MESSAGE_LINK, LinkKind.EMAIL}:
            continue

        if link.kind is LinkKind.IP:
            if link.is_private_ip:
                add(
                    _finding(
                        "link_private_ip",
                        "Ссылка на внутренний IP-адрес",
                        78,
                        "Ссылка ведёт на локальный или служебный IP-адрес (SSRF-риск).",
                        link.normalized,
                    ),
                    link.normalized,
                )
            else:
                add(
                    _finding(
                        "link_ip_address",
                        "Ссылка по IP-адресу",
                        56,
                        "Ссылки на сырой IP-адрес часто используются для фишинга.",
                        link.normalized,
                    ),
                    link.normalized,
                )
            found_url = True
            continue

        if link.kind is not LinkKind.URL or not link.domain:
            continue
        found_url = True
        raw_domain = link.domain.lower().removeprefix("www.")
        analysis_domain = (link.unicode_domain or raw_domain).lower().removeprefix("www.")
        skeleton_domain = latin_skeleton(analysis_domain)
        if link.has_userinfo:
            add(
                _finding(
                    "link_userinfo",
                    "URL с логином перед доменом",
                    88,
                    "Адрес содержит userinfo перед реальным доменом — типичная маскировка фишинга.",
                    link.normalized,
                ),
                raw_domain,
            )

        if link.is_punycode or is_punycode_domain(raw_domain):
            if link.unicode_domain is None:
                add(
                    _finding(
                        "link_punycode_invalid",
                        "Некорректный punycode-домен",
                        86,
                        "Punycode-домен не декодируется и может маскировать другой сайт.",
                        link.normalized,
                    ),
                    raw_domain,
                )
            else:
                add(
                    _finding(
                        "link_punycode",
                        "Домен с punycode/не-ASCII символами",
                        72,
                        "Домен содержит punycode или не-ASCII символы и может имитировать другой сайт.",
                        link.normalized,
                    ),
                    raw_domain,
                )
        elif punycode_host(raw_domain) is not None:
            add(
                _finding(
                    "link_punycode",
                    "Домен с не-ASCII символами",
                    68,
                    "Домен содержит не-ASCII символы и может имитировать другой сайт.",
                    link.normalized,
                ),
                analysis_domain,
            )

        deny_candidates = {raw_domain, analysis_domain, skeleton_domain}
        denied = any(
            link_lists.is_denied_domain(candidate) or domain_matches(candidate, extra_deny_domains)
            for candidate in deny_candidates
            if candidate
        )

        def add_lookalike(
            analysis_domain: str = analysis_domain,
            raw_domain: str = raw_domain,
            link_normalized: str = link.normalized,
        ) -> bool:
            for brand in link_lists.brands:
                if _brand_lookalike(
                    analysis_domain, brand.name, brand.official_domains, brand.aliases
                ):
                    add(
                        _finding(
                            "link_brand_lookalike",
                            f"Домен-двойник бренда «{brand.name}»",
                            92,
                            f"Домен {analysis_domain} имитирует официальный домен бренда {brand.name}.",
                            link_normalized,
                        ),
                        f"{brand.name}:{raw_domain}",
                    )
                    return True
            return False

        if denied:
            # Домен из массового фишинг-фида может одновременно быть
            # brand-lookalike: сохраняем оба findings, не теряя приоритет эвристики.
            if any(
                link_lists.is_denied_feed_domain(candidate)
                for candidate in deny_candidates
                if candidate
            ):
                add_lookalike()
            add(
                _finding(
                    "link_deny_domain",
                    "Домен в чёрном списке",
                    95,
                    "Домен находится в глобальном или локальном чёрном списке.",
                    raw_domain,
                ),
                raw_domain,
            )
            continue

        if link.is_shortener and deny_shorteners:
            add(
                _finding(
                    "link_shortener",
                    "Сокращённая ссылка",
                    48,
                    "Сокращатель скрывает реальный адрес перехода.",
                    link.normalized,
                ),
                raw_domain,
            )

        if add_lookalike():
            continue

        if brands_in_text:
            score = 78 if strong_context else 58
            add(
                _finding(
                    "link_brand_with_external_domain",
                    "Ссылка на сторонний домен рядом с упоминанием бренда",
                    score,
                    "В сообщении упомянут бренд или сервис, но ссылка ведёт на неофициальный домен.",
                    link.normalized,
                ),
                raw_domain,
            )

        if _suspicious_host(analysis_domain):
            add(
                _finding(
                    "link_suspicious_host",
                    "Подозрительный домен",
                    58,
                    "Домен использует типичные для фишинга зоны, шаблоны или слова-приманки.",
                    analysis_domain,
                ),
                analysis_domain,
            )

        path_and_query = link.normalized.split(raw_domain, 1)[-1] if raw_domain else ""
        if len(link.normalized) > 500 or SENSITIVE_PATH_RE.search(path_and_query):
            add(
                _finding(
                    "link_sensitive_path",
                    "Ссылка на страницу входа или подтверждения",
                    60,
                    "Ссылка ведёт на страницу входа, подтверждения, оплаты или восстановления доступа на стороннем домене.",
                    link.normalized,
                ),
                f"{raw_domain}:{path_and_query[:80]}",
            )

    if extraction.obfuscated and not found_url and not extraction.links:
        add(
            _finding(
                "text_obfuscated",
                "Обфускация текста",
                35,
                "В тексте используются приёмы обхода фильтров (разрядка, leet, невидимые символы).",
            ),
            "text",
        )
    _ = Link
    return findings
