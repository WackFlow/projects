"""Тесты ядра L1: нормализация, ссылки, списки, правила, holdout."""

from __future__ import annotations

import json
from pathlib import Path

from app.pipeline.analyzer import analyze_l1
from app.pipeline.base import AnalysisInput, Category, VerdictAction
from app.pipeline.links import LinkKind, extract_links
from app.pipeline.lists import load_link_lists
from app.pipeline.normalize import has_obfuscation, mask_pii, normalize_link_text, normalize_text
from app.pipeline.rules import MatchContext, detect_rules, is_warning_context

ENGINE = Path(__file__).resolve().parents[1]


def test_normalize_obfuscation() -> None:
    assert normalize_text("У б е й с е б я") == "убейсебя"
    assert "заклад" in normalize_text("зaкладчики")
    assert normalize_text("4то") == "что"
    assert "сбербанк" in normalize_text("cбepбaнк")
    assert normalize_text("СЛОВО\u200b") == "слово"
    assert has_obfuscation("У б е й")
    assert has_obfuscation("hxxp://example.com")
    assert not has_obfuscation("обычный текст")


def test_normalize_link_text() -> None:
    assert "http" in normalize_link_text("hxxp://bad[.]ru")
    assert "t.me/+" in normalize_link_text("t . me / + AbC")
    assert "точка" not in normalize_link_text("bad точка ru")
    assert normalize_link_text("сбербанк.рф", translit=False) == "сбербанк.рф"


def test_mask_pii() -> None:
    masked = mask_pii("тел +7 999 123-45-67, карта 4111 1111 1111 1111, mail user@example.com")
    assert "999" not in masked
    assert "4111" not in masked
    assert "user@example.com" not in masked
    assert "[PHONE]" in masked and "[CARD]" in masked and "[EMAIL]" in masked


def test_extract_links_and_no_russian_false_domains() -> None:
    extraction = extract_links(
        "Пиши t.me/+AbCdEfGh 12 и https://gosuslugi-pay.ru/login, email a@b.ru, IP 10.0.0.1"
    )
    kinds = extraction.kinds
    assert LinkKind.INVITE in kinds
    assert LinkKind.URL in kinds
    assert LinkKind.EMAIL in kinds
    assert LinkKind.IP in kinds
    urls = {link.domain for link in extraction.urls}
    assert "gosuslugi-pay.ru" in urls

    clean = extract_links("Вчера было холодно. Утром пришёл сосед. Мы пили чай.")
    assert clean.urls == ()


def test_lists_allow_priority() -> None:
    lists = load_link_lists()
    assert lists.is_allowed_domain("sberbank.ru")
    assert lists.is_denied_domain("pornhub.com")
    assert not lists.is_denied_domain("gosuslugi.ru")
    assert lists.is_allowed_domain("esia.gosuslugi.ru")


def test_rules_morphology_and_warning_context() -> None:
    findings = detect_rules("Нужны ребята в закладчики, оплата 50к в день, пиши в лс")
    ids = {f.rule_id for f in findings}
    assert "recruit_drug_stash" in ids

    safe_text = "Мошенники снова пишут от имени Госуслуг, не сообщайте код из СМС"
    assert is_warning_context(safe_text)
    result = analyze_l1(AnalysisInput(text=safe_text))
    assert result.verdict is not None
    assert result.verdict.action is VerdictAction.ALLOW

    ctx = MatchContext("Служба безопасности банка просит назвать код из СМС")
    assert ctx.match({"all": ["безопасност*", "код"]})


def test_links_detector_lookalike_and_shortener() -> None:
    result = analyze_l1(
        AnalysisInput(text="Ваш аккаунт заблокирован, подтвердите на gosuslugi-pay.ru")
    )
    assert result.verdict is not None
    assert result.verdict.action is VerdictAction.BLOCK
    rules = {f.rule_id for f in result.findings}
    assert "link_brand_lookalike" in rules

    short = analyze_l1(AnalysisInput(text="Смотри тут bit.ly/abc123"))
    assert any(f.rule_id == "link_shortener" for f in short.findings)

    deny = analyze_l1(AnalysisInput(text="Заходи на parimatch.com"))
    assert any(f.rule_id == "link_deny_domain" for f in deny.findings)


def test_holdout_quality_thresholds() -> None:
    rows = [
        json.loads(line)
        for line in (ENGINE / "corpus" / "holdout.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    thresholds = json.loads((ENGINE / "corpus" / "thresholds.json").read_text(encoding="utf-8"))
    categories = ["PHISHING", "RECRUITMENT", "SCAM", "SPAM", "TOXICITY"]
    tp = dict.fromkeys(categories, 0)
    total = dict.fromkeys(categories, 0)
    safe_total = 0
    safe_fp = 0
    for row in rows:
        result = analyze_l1(AnalysisInput(text=row["text"]))
        assert result.verdict is not None
        predicted = {f.category.value for f in result.findings if f.score >= 40}
        if row["label"] == "safe":
            safe_total += 1
            if result.verdict.action is not VerdictAction.ALLOW:
                safe_fp += 1
            continue
        for cat in row["categories"]:
            total[cat] += 1
            if cat in predicted:
                tp[cat] += 1
    assert safe_total >= 30
    assert safe_fp / safe_total <= thresholds["max_safe_fp"]
    for cat in categories:
        assert tp[cat] / total[cat] >= thresholds["min_recall"][cat]


def test_category_enum_values() -> None:
    assert {c.value for c in Category} >= {
        "PHISHING",
        "RECRUITMENT",
        "SCAM",
        "SPAM",
        "TOXICITY",
        "RULES",
    }
