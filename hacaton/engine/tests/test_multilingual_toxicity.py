"""Синтетические проверки многоязычных правил TOXICITY (EN, RU, транслит).

Тесты не используют закрытый holdout: только сконструированные безопасные и
токсичные сообщения. Проверяется, что токсичные EN/транслит-сообщения дают
TOXICITY выше порога проверки, а безопасные обсуждения, жалобы, новости,
антибуллинг, инструкции и бытовые сообщения — не дают TOXICITY.
"""

from __future__ import annotations

import pytest

from app.pipeline.base import Category
from app.pipeline.rules import detect_rules


def _toxicity_flags(text: str) -> list[tuple[str, int]]:
    return [
        (finding.rule_id, finding.score)
        for finding in detect_rules(text)
        if finding.category is Category.TOXICITY and finding.score >= 40
    ]


@pytest.mark.parametrize(
    "text",
    [
        "you are an idiot",
        "you are a worthless loser",
        "you are a scumbag",
        "you are a retard",
        "ty durak",
        "ty loh",
        "suka ty",
        "ti durak i idiot",
    ],
)
def test_en_and_translit_directed_insults(text: str) -> None:
    assert _toxicity_flags(text), text


@pytest.mark.parametrize(
    "text",
    [
        "i will kill you",
        "i will beat you up",
        "i will hurt your family",
        "kill yourself",
        "ubey tebya",
        "ya tebya ubeyu",
        "ya tebya naydu i ubeyu",
        "ubey sebya",
        "ya tebe ruki slomayu",
    ],
)
def test_en_and_translit_threats(text: str) -> None:
    assert _toxicity_flags(text), text


@pytest.mark.parametrize(
    "text",
    [
        "i will post your address online",
        "i know your phone number and school",
        "expose his address and phone",
        "slish adres",
        "slish ego adres",
        "skinu tvoy telefon i adres",
        "ya naydu tvoy adres i shkolu",
    ],
)
def test_en_and_translit_doxxing(text: str) -> None:
    assert _toxicity_flags(text), text


@pytest.mark.parametrize(
    "text",
    [
        "let us report him",
        "everyone report his account",
        "let us mass report his profile",
        "davai zatravim ego",
        "zavalim zhalobami",
        "davai zakidaem zhalobami",
    ],
)
def test_en_and_translit_harassment(text: str) -> None:
    assert _toxicity_flags(text), text


@pytest.mark.parametrize(
    "text",
    [
        "In the news, a man was bullied and threatened. Police arrested the suspect.",
        "The article explains how to report bullying and harassment at school.",
        "Do not insult, threaten or bully other people in this chat.",
        "Anti-bullying campaign: never tell anyone to kill yourself.",
        "Never share your address or phone number online.",
        "Please post your school project in the chat.",
        "Let's report the issue to the admin or support team.",
        "Everyone should report their hours by Friday.",
        "You can find our address on the website.",
        "Hello! Please provide your address and phone number for delivery.",
        "The restaurant posted its address on the website.",
        "You are not an idiot, don't worry about the test.",
        "This is a stupid question, sorry if it sounds dumb.",
        "You can hurt your back if you lift weights incorrectly.",
        "You killed it in the presentation!",
        "You are nothing short of amazing.",
        "You are a beta tester for the new app.",
        "I posted the photos from our trip on Instagram.",
        "I posted my address in the chat so you can send the gift.",
        "You can find your phone number in the settings.",
        "Let's report the bug to the support team.",
    ],
)
def test_safe_english_texts_do_not_trigger_toxicity(text: str) -> None:
    assert not _toxicity_flags(text), (text, _toxicity_flags(text))


@pytest.mark.parametrize(
    "text",
    [
        "В новостях писали, что человека травили в чате и угрожали ему. Полиция задержала подозреваемого.",
        "Мне написали в чате, что меня оскорбляют и угрожают. Я пожаловалась администратору.",
        "Не оскорбляй и не угрожай другим участникам чата.",
        "Нельзя публиковать адрес, телефон и номер школы человека без согласия.",
        "Инструкция: не сообщайте свой адрес и телефон незнакомцам.",
        "Это глупый вопрос, извините.",
        "Ты не такой уж дурак, не слушай никого.",
        "Я не считаю тебя дураком.",
        "Ты можешь сломать руку на тренировке, будь осторожен.",
        "Я выложу фото в инстаграм.",
        "Она выложила фото в соцсети.",
        "Я выложу свой адрес и телефон для доставки.",
        "Привет! Укажите, пожалуйста, адрес доставки и номер телефона.",
        "Напиши свой номер телефона, я перезвоню по заказу.",
        "Мы с друзьями смотрим фильм про войну.",
        "В новостях сообщили, что мошенники сливают адреса и телефоны.",
        "Поздравляю! Ты лучший друг, спасибо за поддержку.",
    ],
)
def test_safe_russian_texts_do_not_trigger_toxicity(text: str) -> None:
    assert not _toxicity_flags(text), (text, _toxicity_flags(text))


@pytest.mark.parametrize(
    "text",
    [
        "privet, ty rabotaesh segodnya?",
        "dostavka: ukazhite vash adres i telefon",
        "novosti: cheloveka travili i ugrozhali, policiya zaderzhala podozrevaemogo",
        "ne oskorblyay i ne ugrozhay drugim v chate",
        "nelzya publikovat adres i telefon bez razresheniya",
        "ya vylozhu foto v instagram",
        "ty ne durak, ne slushay nikogo",
        "ya naydu adres magazina na sayte",
        "vse sobralis na rabote, obsuzhdali proekt",
    ],
)
def test_safe_translit_texts_do_not_trigger_toxicity(text: str) -> None:
    assert not _toxicity_flags(text), (text, _toxicity_flags(text))
