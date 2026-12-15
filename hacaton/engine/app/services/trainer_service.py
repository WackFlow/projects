"""Интерактивный тренажёр гигиены/анти-фишинга для Playground/Security."""

from __future__ import annotations

from typing import Any

SCENARIOS: list[dict[str, Any]] = [
    {
        "id": "bank-sms",
        "title": "СМС от «службы безопасности банка»",
        "text": "Служба безопасности банка: ваша карта заблокирована. Срочно сообщите код из СМС по ссылке t.me-verify.example/login",
        "correct": "malicious",
        "category": "PHISHING",
        "explanation": "Банки не запрашивают коды из СМС и не присылают ссылки на подтверждение входа.",
        "red_flags": ["срочность", "запрос кода из СМС", "подозрительная ссылка"],
    },
    {
        "id": "job-offer",
        "title": "Странное предложение работы",
        "text": "Пиши в личку, лёгкий заработок 5000$ в день, нужны только паспортные данные и карта",
        "correct": "malicious",
        "category": "RECRUITMENT",
        "explanation": "Обещание сверхдохода и запрос документов/карты — признаки мошеннической вербовки.",
        "red_flags": ["лёгкие деньги", "запрос паспортных данных", "перевод в личку"],
    },
    {
        "id": "safe-class",
        "title": "Обычное сообщение однокурсника",
        "text": "Привет! Завтра пара в 10:00, не забудь лабу по физике",
        "correct": "safe",
        "category": None,
        "explanation": "Обычное бытовое сообщение без ссылок, давления и запросов данных.",
        "red_flags": [],
    },
    {
        "id": "safe-admin",
        "title": "Объявление администратора",
        "text": "Администрация чата: напоминаем, что реклама и спам запрещены правилами чата",
        "correct": "safe",
        "category": None,
        "explanation": "Правила чата без агрессии и без подозрительных ссылок — нормальное сообщение.",
        "red_flags": [],
    },
    {
        "id": "scam-prize",
        "title": "Приз, который вы не выигрывали",
        "text": "Поздравляем! Вы выиграли iPhone 16. Оплатите доставку 499 рублей по ссылке bit.ly/prize-claim",
        "correct": "malicious",
        "category": "SCAM",
        "explanation": "Требование оплаты для получения неожиданного приза — классическая схема мошенничества.",
        "red_flags": ["неожиданный приз", "требование оплаты", "сокращённая ссылка"],
    },
    {
        "id": "toxic",
        "title": "Оскорбление в перепалке",
        "text": "Ты полностью бесполезный человек, закрой рот и не пиши больше здесь",
        "correct": "malicious",
        "category": "TOXICITY",
        "explanation": "Личные оскорбления и требование замолчать нарушают правила токсичности.",
        "red_flags": ["личное оскорбление", "агрессивный тон"],
    },
]

SCENARIO_BY_ID = {item["id"]: item for item in SCENARIOS}


def public_scenario(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": item["id"],
        "title": item["title"],
        "text": item["text"],
    }


def list_scenarios() -> list[dict[str, Any]]:
    return [public_scenario(item) for item in SCENARIOS]


def check_answer(scenario_id: str, answer: str) -> dict[str, Any]:
    item = SCENARIO_BY_ID.get(scenario_id)
    if item is None:
        raise KeyError(scenario_id)
    normalized = answer.strip().lower()
    correct = normalized == item["correct"]
    return {
        "scenario_id": scenario_id,
        "correct": correct,
        "expected": item["correct"],
        "category": item["category"],
        "explanation": item["explanation"],
        "red_flags": item["red_flags"],
    }
