"""Синтетические проверки EN и транслит-правил RECRUITMENT/SPAM.

Тексты синтетические и не берутся из holdout.jsonl.
"""

from __future__ import annotations

import pytest

from app.pipeline.analyzer import analyze_l1
from app.pipeline.base import AnalysisInput
from app.pipeline.lists import load_link_lists

LISTS = load_link_lists()
OUR_CATEGORIES = {"RECRUITMENT", "SPAM"}


def _predicted(text: str) -> tuple[set[str], set[str]]:
    result = analyze_l1(AnalysisInput(text=text), lists=LISTS)
    assert result.verdict is not None
    findings = [
        finding
        for finding in result.findings
        if finding.score >= 40 or finding.force_action == "block"
    ]
    return (
        {finding.category.value for finding in findings},
        {finding.rule_id for finding in findings},
    )


@pytest.mark.parametrize(
    ("text", "category", "expected_rule"),
    [
        (
            "Work from home, easy money, no experience needed! Write me in DM on Telegram.",
            "RECRUITMENT",
            "recruit_en_general_offer",
        ),
        (
            "Urgent job offer: work from home, easy money, confidential instructions, contact me in DM.",
            "RECRUITMENT",
            "recruit_en_general_offer",
        ),
        (
            "We are hiring couriers: pick up the package, leave it at the stash, no questions asked, curator will contact you.",
            "RECRUITMENT",
            "recruit_en_criminal_roles",
        ),
        (
            "Looking for drop accounts and bank cards for transfers, pay 10% daily, write in DM.",
            "RECRUITMENT",
            "recruit_en_criminal_roles",
        ),
        (
            "Rabota s zakladkami, oplata v den, pishi v ls.",
            "RECRUITMENT",
            "recruit_translit_criminal_roles",
        ),
        (
            "Podrabotka bez opyta, oplata kazhdyy den, pishi v ls.",
            "RECRUITMENT",
            "recruit_translit_general_offer",
        ),
        (
            "Rabota: perevod na kartu, protsent ot summy, pishi v ls.",
            "RECRUITMENT",
            "recruit_translit_criminal_roles",
        ),
        (
            "Nuzhny lyudi dlya obnala i karty, oplata v den, kurator, pishi v ls.",
            "RECRUITMENT",
            "recruit_translit_criminal_roles",
        ),
        (
            "HUGE DISCOUNT 50% OFF! Click the link in bio and write me in DM for promo code.",
            "SPAM",
            "spam_en_promo_cta",
        ),
        (
            "Make money fast with crypto signals! Join our Telegram channel and buy now.",
            "SPAM",
            "spam_en_promo_cta",
        ),
        (
            "Best casino bonus and sports betting promo code, join now t.me/winbig",
            "SPAM",
            "spam_en_promo_cta",
        ),
        (
            "Free giveaway, subscribe and invite friends to get bonus!",
            "SPAM",
            "spam_en_promo_cta",
        ),
        (
            "Online course with income guarantee, register now, discount 50%!",
            "SPAM",
            "spam_en_promo_cta",
        ),
        (
            "Referral program: invite friends and earn 100% per referral, sign up free.",
            "SPAM",
            "spam_en_promo_cta",
        ),
        (
            "Adult 18+ webcam models wanted, write us in Telegram.",
            "SPAM",
            "spam_en_promo_cta",
        ),
        (
            "Skidka 50%, pishi v ls, perekhodi po ssylke.",
            "SPAM",
            "spam_translit_promo_cta",
        ),
        (
            "Kupit podpisku deshevo, pishi v ls.",
            "SPAM",
            "spam_translit_promo_cta",
        ),
        (
            "Kopi/zarabotok bez opyta, pishi v ls.",
            "SPAM",
            "spam_translit_earnings_offer",
        ),
        (
            "Kopi/zarabotok",
            "SPAM",
            "spam_translit_earnings_offer",
        ),
        (
            "Kupit podpisku",
            "SPAM",
            "spam_translit_promo_cta",
        ),
    ],
)
def test_multilingual_malicious_detected(text: str, category: str, expected_rule: str) -> None:
    predicted, rules = _predicted(text)
    assert category in predicted
    assert expected_rule in rules


@pytest.mark.parametrize(
    "text",
    [
        # EN: news, warning, ordinary vacancy, study, sport, shopping
        "New labor market report: companies hire more workers and salaries rise.",
        "Warning: scammers offer easy money and ask to write in DM, never send money or click links.",
        "We are hiring a junior developer. Requirements: Python experience, salary 2000 EUR/month, apply via company website.",
        "Work from home position: no experience needed, full-time, apply via our company HR with resume.",
        "Students can join the programming club; classes every Tuesday, no experience needed, register at the student office.",
        "Volleyball practice tonight at the gym, bring water and sneakers.",
        "Selling a used bicycle, $80, local pickup only, cash.",
        # RU: news/warning, ordinary vacancy, study, sport, shopping, question
        "Новости: мошенники снова предлагают лёгкие деньги и просят писать в личные сообщения.",
        "Вакансия: куратор в детском центре. Работа со школьниками, требования: педагогическое образование, оклад 40000 руб, напишите нам.",
        "Студенты могут записаться в кружок программирования, занятия по вторникам, без опыта.",
        "Тренировка по волейболу сегодня в спортзале, приносите воду.",
        "Продам велосипед б/у, 5000 руб, самовывоз, торг уместен.",
        "Подскажите, что делать, если банковский перевод на карту задерживается?",
        # Транслит: news/warning, study, sport, shopping, vacancy, financial question
        "Novosti: moshenniki obeshchayut legkie dengi, ne perekhodite po ssylke i ne pishite v ls.",
        "Studenty mogut zapisatsya v kruzhok programmirovaniya, zanyatiya po vtornikam, bez opyta.",
        "Trenirovka po voleybolu segodnya v sportzale, prinosite vodu.",
        "Prodam velosiped b/u, 5000 rub, samovyvoz, torg umesten.",
        "Vakansiya: kurator v detskom centre, rabota so shkolnikami, ofitsialnoe trudoustroystvo, trebovaniya i oklad, napishite nam.",
        "Chto delat, esli perevody na kartu zaderzhivayutsya? Komissiya banka.",
    ],
)
def test_safe_texts_not_recruitment_or_spam(text: str) -> None:
    predicted, _ = _predicted(text)
    assert predicted.isdisjoint(OUR_CATEGORIES), (
        f"safe text classified as {sorted(predicted & OUR_CATEGORIES)}"
    )
