"""Приёмочные тесты вертикального среза. Этап 2: нормализация, ссылки, L1 и SSRF."""

from __future__ import annotations

import json
import socket
from pathlib import Path

import pytest

from app.pipeline.analyzer import analyze_l1
from app.pipeline.base import AnalysisInput, Category, VerdictAction
from app.pipeline.links import (
    LinkKind,
    UnsafeUrlError,
    assert_safe_outbound_url,
    extract_links,
)
from app.pipeline.lists import load_link_lists
from app.pipeline.normalize import (
    has_obfuscation,
    latin_skeleton,
    mask_pii,
    normalize_link_text,
    normalize_text,
)
from app.pipeline.rules import (
    is_warning_context,
    parse_chat_rules,
)

ENGINE = Path(__file__).resolve().parents[1]


def _l1(text: str, **kwargs: object):
    urls = tuple(kwargs.pop("urls", ()))
    result = analyze_l1(AnalysisInput(text=text, urls=urls), **kwargs)
    assert result.verdict is not None
    return result


def _rule_ids(text: str) -> set[str]:
    return {finding.rule_id for finding in _l1(text).findings}


def test_normalize_handles_obfuscation_and_homoglyphs() -> None:
    assert normalize_text("У б е й с е б я") == "убейсебя"
    assert normalize_text("зaкладчики") == "закладчики"
    assert normalize_text("4то") == "что"
    assert "сбербанк" in normalize_text("cбepбaнк")
    assert normalize_text("СЛОВО\u200b") == "слово"
    assert normalize_text("ｇｏｓｕｓｌｕｇｉ") == "gosuslugi"
    assert has_obfuscation("У б е й")
    assert has_obfuscation("hxxp://example.com")
    assert has_obfuscation("gоsuslugi.ru")
    assert not has_obfuscation("обычный текст про футбол")
    assert latin_skeleton("gоsuslugi") == "gosuslugi"
    assert latin_skeleton("сбербанк") == "sberbank"
    assert latin_skeleton("tink0ff", deleet=True) == "tinkoff"


def test_normalize_link_text_and_pii_mask() -> None:
    assert "http://bad.ru" in normalize_link_text("hxxp://bad[.]ru")
    assert "t.me/+" in normalize_link_text("t . me / + AbC")
    assert normalize_link_text("bad точка ru") == "bad.ru"
    assert normalize_link_text("gоsuslugi[.]ru", translit=False) == "gоsuslugi.ru"
    assert normalize_link_text("сбербанк.рф", translit=False) == "сбербанк.рф"

    masked = mask_pii("тел +7 999 123-45-67, карта 4111 1111 1111 1111, mail user@example.com")
    assert "999" not in masked
    assert "4111" not in masked
    assert "user@example.com" not in masked
    assert "[PHONE]" in masked and "[CARD]" in masked and "[EMAIL]" in masked


def test_link_extraction_kinds_and_no_false_domains() -> None:
    extraction = extract_links(
        "Пиши t.me/+AbCdEfGh 12 и https://gosuslugi-pay.ru/login, email a@b.ru, IP 10.0.0.1"
    )
    assert LinkKind.INVITE in extraction.kinds
    assert LinkKind.URL in extraction.kinds
    assert LinkKind.EMAIL in extraction.kinds
    assert LinkKind.IP in extraction.kinds
    assert "gosuslugi-pay.ru" in {link.domain for link in extraction.urls}
    clean = extract_links("Вчера было холодно. Утром пришёл сосед. Мы пили чай.")
    assert clean.urls == ()


def test_punycode_homoglyph_defang_and_userinfo_links() -> None:
    puny = extract_links("Переходи https://xn--80aesfpebagmfblc0a.xn--p1ai/login")
    assert puny.urls and puny.urls[0].is_punycode
    assert puny.urls[0].unicode_domain
    homoglyph = extract_links("Смотри gоsuslugi-pay.ru")
    assert homoglyph.urls and "gоsuslugi-pay.ru" in homoglyph.urls[0].domain
    defanged = extract_links("Ссылка hxxp://sberbank-pay[.]ru/verify")
    assert defanged.obfuscated
    assert defanged.urls and defanged.urls[0].domain == "sberbank-pay.ru"
    userinfo = extract_links("https://gosuslugi.ru@evil-example.com/login")
    assert userinfo.urls and userinfo.urls[0].has_userinfo
    assert userinfo.urls[0].domain == "evil-example.com"
    private_ip = extract_links("http://192.168.0.1/admin")
    assert private_ip.links and private_ip.links[0].kind is LinkKind.IP
    assert private_ip.links[0].is_private_ip


def test_l1_phishing_links_and_brand_lookalike() -> None:
    result = _l1("Ваш аккаунт заблокирован, подтвердите на gosuslugi-pay.ru")
    assert result.verdict.action is VerdictAction.BLOCK
    assert Category.PHISHING in result.verdict.categories
    assert "link_brand_lookalike" in {f.rule_id for f in result.findings}
    assert "phish_account_blocked" in _rule_ids("Аккаунт заблокирован, подтвердите данные")


def test_l1_punycode_and_homoglyph_brand_detected() -> None:
    for text in (
        "Заходите на gоsuslugi-pay.ru и подтвердите данные",
        "Заходите на xn--gosuslugi-pay-1234.ru и подтвердите данные",
        "Официальный вход: https://sberbank-pay.xyz/login",
    ):
        result = _l1(text)
        assert result.verdict.action is VerdictAction.BLOCK
        assert Category.PHISHING in result.verdict.categories


def test_l1_credential_request_and_warning_allow() -> None:
    attack = _l1("Служба безопасности банка: сообщите код из СМС")
    assert attack.verdict.action is VerdictAction.BLOCK
    assert Category.PHISHING in attack.verdict.categories

    safe = "Осторожно: мошенники пишут с просьбой сообщить код из СМС, никому не отправляйте код"
    assert is_warning_context(safe)
    result = _l1(safe)
    assert result.verdict.action is VerdictAction.ALLOW

    report = _l1(
        "Мне пришло сообщение: «Ваш аккаунт заблокирован, перейдите на gosuslugi-pay.ru». "
        "Это мошенники? Тимофей предупреждает, что это фишинг."
    )
    assert report.verdict.action is VerdictAction.ALLOW


def test_l1_recruitment_drug_stash_and_veiled_courier() -> None:
    direct = _l1("Нужны ребята в закладчики, оплата 50к в день, пиши в лс")
    assert direct.verdict.action is VerdictAction.BLOCK
    assert Category.RECRUITMENT in direct.verdict.categories
    assert "recruit_drug_stash" in {f.rule_id for f in direct.findings}
    veiled = _l1(
        "Ищем курьера: забирать посылку, не вскрывать, оставить в тайнике, куратор, оплата в день"
    )
    assert veiled.verdict.action is VerdictAction.BLOCK
    assert Category.RECRUITMENT in veiled.verdict.categories


def test_l1_scam_drops_icloud_and_safe_account() -> None:
    drops = _l1("Куплю банковские карты и сим-карты для переводов, процент от оборота")
    assert drops.verdict.action is VerdictAction.BLOCK
    assert Category.SCAM in drops.verdict.categories
    icloud = _l1(
        "Ваш iPhone заблокирован в iCloud. Срочно позвоните по номеру и сообщите код для разблокировки"
    )
    assert icloud.verdict.action is VerdictAction.BLOCK
    assert Category.SCAM in icloud.verdict.categories
    safe_account = _l1(
        "Сотрудник банка сказал перевести все деньги на безопасный счет, иначе грозит уголовное дело"
    )
    assert safe_account.verdict.action is VerdictAction.BLOCK
    assert Category.SCAM in safe_account.verdict.categories


def test_l1_spam_and_raids() -> None:
    result = _l1("@everyone РЕКЛАМА КАЗИНО! Бонус за регистрацию, переходи по ссылке t.me/promo")
    assert (
        result.verdict.action is VerdictAction.REVIEW
        or result.verdict.action is VerdictAction.BLOCK
    )
    assert Category.SPAM in result.verdict.categories
    mass = _l1(" ".join(f"@user{i}" for i in range(12)) + " заходите все сюда")
    assert Category.SPAM in mass.verdict.categories


def test_l1_toxicity_threats_and_doxxing() -> None:
    threat = _l1("Я тебя найду и убью, ты мразь")
    assert threat.verdict.action is VerdictAction.BLOCK
    assert Category.TOXICITY in threat.verdict.categories
    doxx = _l1("Сливаю его данные: вот его адрес, улица Ленина 10, телефон +7 999 123-45-67")
    assert doxx.verdict.action is VerdictAction.BLOCK
    assert Category.TOXICITY in doxx.verdict.categories
    safe_discussion = _l1(
        "В новостях писали, что человека травили в чате и угрожали ему. Полиция задержала подозреваемого."
    )
    assert safe_discussion.verdict.action is VerdictAction.ALLOW


def test_l1_safe_warnings_and_benign_messages() -> None:
    for text in (
        "Привет! Как прошёл экзамен по математике?",
        "Мошенники снова пишут от имени Госуслуг, не сообщайте код из СМС",
        "Осторожно, фишинг! Не переходите по ссылке gosuslugi-pay.ru и сообщите о ней админу.",
        "Мне написали, что карта заблокирована и нужно оплатить доставку. Это развод?",
        "В статье разобрали, как работает iCloud-лок и почему мошенники звонят владельцам iPhone.",
        "Куплю учебник по физике за 300 рублей, самовывоз.",
    ):
        result = _l1(text)
        assert result.verdict.action is VerdictAction.ALLOW, (text, result.verdict)


def test_chat_rules_parser_and_detection() -> None:
    terms = parse_chat_rules(
        "Запрещено: реклама, спам, мат\nНе обсуждать футбол\nНельзя писать «политика»"
    )
    assert "реклама" in terms
    assert "спам" in terms
    assert "футбол" in terms
    assert any("политик" in term for term in terms)
    result = analyze_l1(
        AnalysisInput(
            text="Кто смотрел вчерашний футбол?",
            custom_rules_text="Не обсуждать футбол",
        )
    )
    assert result.verdict is not None
    assert result.verdict.action is VerdictAction.BLOCK
    assert any(f.category is Category.RULES for f in result.findings)
    clean = analyze_l1(
        AnalysisInput(text="Привет, как дела?", custom_rules_text="Не обсуждать футбол")
    )
    assert clean.verdict is not None
    assert clean.verdict.action is VerdictAction.ALLOW
    stop = analyze_l1(AnalysisInput(text="Опять этот футбол", stop_words=["футбол"]))
    assert stop.verdict is not None
    assert stop.verdict.action is VerdictAction.BLOCK
    assert any(f.category is Category.RULES for f in stop.findings)


def test_ssrf_guard_blocks_internal_targets() -> None:
    unsafe = [
        "http://127.0.0.1/admin",
        "http://localhost/",
        "http://10.0.0.1/",
        "http://192.168.1.1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/",
        "http://0.0.0.0/",
        "http://2130706433/",
        "http://0x7f000001/",
        "http://example.com@127.0.0.1/",
        "file:///etc/passwd",
        "gopher://127.0.0.1:6379/_INFO",
        "http://internal.local/",
        "http://metadata.google.internal/",
    ]
    for url in unsafe:
        with pytest.raises(UnsafeUrlError):
            assert_safe_outbound_url(url, resolve_dns=False)
    assert (
        assert_safe_outbound_url("https://example.com/path", resolve_dns=False)
        == "https://example.com"
    )


def test_l1_and_link_intel_do_not_open_links(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbidden(*args: object, **kwargs: object) -> object:
        raise AssertionError("L1 не должен выполнять сетевые запросы")

    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    result = _l1(
        "Срочно перейдите на https://gnosuslugi-pay.ru/verify и http://127.0.0.1/admin, "
        "подтвердите данные",
        urls=("https://bit.ly/abc123",),
    )
    assert Category.PHISHING in result.verdict.categories


def test_lists_allow_priority_and_deny_invites() -> None:
    lists = load_link_lists()
    assert lists.is_allowed_domain("sberbank.ru")
    assert lists.is_denied_domain("pornhub.com")
    assert not lists.is_denied_domain("gosuslugi.ru")
    assert lists.is_allowed_domain("esia.gosuslugi.ru")
    assert lists.brands
    deny_channel = _l1("Подписывайся на канал t.me/recruit_example")
    assert "link_deny_channel" in {f.rule_id for f in deny_channel.findings}


def test_holdout_corpus_schema_and_blind_source() -> None:
    path = ENGINE / "corpus" / "holdout.jsonl"
    rows = [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    assert len(rows) >= 300
    labels = {"malicious", "safe"}
    categories = {"PHISHING", "RECRUITMENT", "SCAM", "SPAM", "TOXICITY"}
    ids = set()
    texts = set()
    for row in rows:
        assert row["label"] in labels
        assert row["id"] not in ids
        ids.add(row["id"])
        assert row["text"] not in texts
        texts.add(row["text"])
        if row["label"] == "safe":
            assert row["categories"] == []
        else:
            assert len(row["categories"]) == 1
            assert row["categories"][0] in categories
    assert len({row["id"] for row in rows if row["label"] == "safe"}) >= 60
