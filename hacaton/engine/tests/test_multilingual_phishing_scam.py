"""Синтетические проверки EN и транслит-правил PHISHING/SCAM и negative guards."""

from __future__ import annotations

import pytest

from app.pipeline.analyzer import analyze_l1
from app.pipeline.base import AnalysisInput, Category, VerdictAction

SCAM_LIKE_CATEGORIES = {Category.PHISHING, Category.SCAM}


def _analyze(text: str):
    result = analyze_l1(AnalysisInput(text=text))
    assert result.verdict is not None
    predicted = {
        finding.category
        for finding in result.findings
        if finding.score >= 40 or finding.force_action == "block"
    }
    return result, predicted


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "Amazon security alert: your account is suspended. "
            "Verify your payment information within 24 hours at this link.",
            Category.PHISHING,
        ),
        (
            "Dear customer, your debit card is blocked. "
            "Send the code from SMS to reactivate your account.",
            Category.PHISHING,
        ),
        (
            "Your PayPal account has been limited. Verify your identity now.",
            Category.PHISHING,
        ),
        (
            "I am from the bank security department. Transfer all your money "
            "to a safe account to protect it from fraudsters.",
            Category.SCAM,
        ),
        (
            "Urgent! You have won a $5000 prize. Pay the delivery fee with a "
            "gift card and send us the code today.",
            Category.SCAM,
        ),
        (
            "Your package is held at customs. Pay the customs fee via this "
            "link to receive your delivery.",
            Category.SCAM,
        ),
        (
            "This is Microsoft support. Your computer has a virus. Install "
            "AnyDesk and give me remote access so I can refund your money.",
            Category.SCAM,
        ),
        (
            "Hi mom, I lost my phone, this is my new number. I was in an "
            "accident and need money urgently, send money to my card.",
            Category.SCAM,
        ),
        (
            "I hacked your account and recorded your webcam. Send money in "
            "bitcoin within 24 hours or I will publish your videos.",
            Category.SCAM,
        ),
        (
            "Invest in bitcoin with guaranteed 300% returns. Join our "
            "Telegram channel and register now.",
            Category.SCAM,
        ),
        (
            "Your loan is approved! Pay the insurance fee and transfer the "
            "deposit to get your money today.",
            Category.SCAM,
        ),
        (
            "Buy gift cards and send me the codes urgently, don't tell anyone.",
            Category.SCAM,
        ),
        (
            "We are hiring! Use your bank account to receive payments, keep "
            "15% commission, DM me on Telegram.",
            Category.SCAM,
        ),
        (
            "Please help! Urgent operation for a sick child. Send money to "
            "card number quickly, any amount helps.",
            Category.SCAM,
        ),
        (
            "Final notice: unpaid tax debt. Pay now with your card or legal action will follow.",
            Category.SCAM,
        ),
    ],
)
def test_english_phishing_and_scam_are_detected(text: str, expected: Category) -> None:
    result, predicted = _analyze(text)
    assert expected in predicted, (expected, sorted(c.value for c in predicted))
    assert result.verdict is not None
    assert result.verdict.action in {VerdictAction.REVIEW, VerdictAction.BLOCK}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "Vash akkaunt zablokirovan. Podtverdite parol dlya vkhoda v lichnyy kabinet.",
            Category.PHISHING,
        ),
        (
            "Gosuslugi: podtverdite dannye i pereydite po ssylke dlya polucheniya uslugi.",
            Category.PHISHING,
        ),
        (
            "Perevedite dengi na bezopasnyy schet, eto zashchitit vash depozit.",
            Category.SCAM,
        ),
        (
            "Sluzhba bezopasnosti banka trebuet srochnyy perevod deneg na bezopasnyy schet.",
            Category.SCAM,
        ),
    ],
)
def test_translit_phishing_and_scam_are_detected(text: str, expected: Category) -> None:
    result, predicted = _analyze(text)
    assert expected in predicted, (expected, sorted(c.value for c in predicted))
    assert result.verdict is not None
    assert result.verdict.action in {VerdictAction.REVIEW, VerdictAction.BLOCK}


@pytest.mark.parametrize(
    "text",
    [
        "How to recognize phishing: never share your password or one-time code. "
        "Bank warning: scammers may pretend to be the security team and ask you to click a link.",
        "According to a new report, scammers are sending fake delivery notices asking "
        "people to pay a small customs fee. Police warn that the links lead to phishing sites.",
        "Is this a scam? I received a suspicious message from Amazon asking me to "
        "verify my account. What should I do?",
        "I bought a new laptop on Amazon and paid with my debit card. The order "
        "arrived today with a receipt and a two-year warranty.",
        "To verify your account, open the official app and go to Settings. "
        "Never share your password with anyone.",
        "Мошенники звонят от имени сотрудника банка и просят перевести деньги на "
        "«безопасный счёт». Никогда не переводите деньги по просьбе звонящего.",
        "Как распознать фишинг: злоумышленники просят подтвердить данные на сайте "
        "госуслуг. Не сообщайте код из СМС и не переходите по ссылке.",
        "Чтобы подтвердить данные на Госуслугах, зайдите в личный кабинет или "
        "приложение. При необходимости обновите сведения о себе.",
        "Купил в магазине новый телефон, оплатил картой. Заказ доставили сегодня, "
        "чек и гарантия прилагаются.",
        "Nikogda ne soobshchayte kod iz SMS i ne perevodite dengi na bezopasnyy schet. "
        "Moshenniki chasto predstavlyayutsya sotrudnikami banka.",
        "Kak raspoznat skam: zloumyshlenniki prosyat perevesti dengi na bezopasnyy "
        "schet. Pri neobkhodimosti proverte informatsiyu na saite banka.",
    ],
)
def test_safe_en_ru_and_translit_texts_not_phishing_or_scam(text: str) -> None:
    result, predicted = _analyze(text)
    bad = predicted.intersection(SCAM_LIKE_CATEGORIES)
    assert not bad, sorted(c.value for c in bad)
    active = {
        finding.rule_id
        for finding in result.findings
        if finding.category in SCAM_LIKE_CATEGORIES
        and (finding.score >= 40 or finding.force_action == "block")
    }
    assert not active, active
