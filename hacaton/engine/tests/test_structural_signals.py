"""Synthetic contrasts for link canonicalization and local offer cues."""

import pytest

from app.pipeline.analyzer import analyze_l1
from app.pipeline.base import AnalysisInput, Category
from app.pipeline.links import LinkKind, extract_links
from app.pipeline.rules import analyze_context, default_rules, detect_rules, load_rules


@pytest.mark.parametrize(
    "text",
    [
        "Контакт: ＠ o r b i t 7",
        "Пиши [at] orb\u200bit7",
        "т [.] м е / orbit7",
        "@orbit7",
    ],
)
def test_disguised_channel_policy(text: str) -> None:
    result = analyze_l1(AnalysisInput(text=text), extra_deny_channels=frozenset({"orbit7"}))
    assert any(f.rule_id == "link_deny_channel" for f in result.findings)


def test_defanged_url_and_case_sensitive_invite() -> None:
    links = extract_links("h x x p s : / / nebula (dot) test / home т . m е / + QwErTy")
    assert any(link.domain == "nebula.test" for link in links.links)
    assert any(link.invite_hash == "QwErTy" for link in links.links)


@pytest.mark.parametrize("text", ["team@orbit7.test", "@orbit7.test", "@abcd", "@" + "x" * 33])
def test_not_a_handle(text: str) -> None:
    assert not any(link.kind is LinkKind.MENTION for link in extract_links(text).links)


@pytest.mark.parametrize(
    ("text", "rule", "category"),
    [
        (
            "Переходите в клуб nebula.test/auth и авторизуйтесь по телефону",
            "phish_invited_login",
            Category.PHISHING,
        ),
        (
            "Предварительно внесите пошлину, затем выигрыш поступит в кассу",
            "scam_advance_fee",
            Category.SCAM,
        ),
        ("Стейкинг USDT: гарантируем 7% за час", "scam_deposit_yield", Category.SCAM),
        ("Отправьте нам 85 евро и вернем вдвое больше", "scam_transfer_return", Category.SCAM),
        ("Куплю паспортные данные за BTC", "scam_data_trade", Category.SCAM),
        (
            "Обмен BTC без комиссии, переходите в приложение",
            "spam_promoted_exchange",
            Category.SPAM,
        ),
        ("Микрозаймы без проверок, решение за 12 минут", "spam_fast_credit", Category.SPAM),
        ("Продаем лампы оптом, отправка почтой, звоните", "spam_sales_pitch", Category.SPAM),
    ],
)
def test_local_offer(text: str, rule: str, category: Category) -> None:
    result = analyze_l1(AnalysisInput(text=text))
    assert any(
        f.rule_id == rule and f.category == category and f.score >= 40 for f in result.findings
    )


@pytest.mark.parametrize(
    "text",
    [
        "Спасибо @orbit7 за лекцию",
        "Вклад под 9% годовых уже закрыт",
        "Семинар про ставки по кредитам без залога",
        "Осторожно, мошенники обещают: «Стейкинг с доходом 8% в день»",
    ],
)
def test_benign_context(text: str) -> None:
    result = analyze_l1(AnalysisInput(text=text))
    assert result.verdict and result.verdict.action.value == "allow"


@pytest.mark.parametrize(
    "text",
    [
        "Сравниваем курс BTC и USDT за месяц",
        "Сначала оплатите пошлину в кассе музея",
        "В каталоге лампы оптом, доставка по четвергам",
    ],
)
def test_incomplete_offers_do_not_add_evidence(text: str) -> None:
    # Existing YAML rules already flag these; compare the complete findings, not just verdicts.
    assert detect_rules(text, default_rules()) == detect_rules(text, load_rules())


def test_secrecy_is_not_a_report() -> None:
    assert not analyze_context("Курьер с тайниками, без лишних вопросов").warning
    assert analyze_context("Вопрос: как распознать мошенников при поиске курьера?").warning
