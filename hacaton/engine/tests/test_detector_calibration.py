import pytest

from app.pipeline.analyzer import analyze_l1
from app.pipeline.base import AnalysisInput, Category, Verdict, VerdictAction


def _check(text: str) -> Verdict:
    verdict = analyze_l1(AnalysisInput(text=text)).verdict
    assert verdict is not None
    return verdict


@pytest.mark.parametrize(
    "text",
    [
        "удали его",
        "удалите их",
        "чтобы куратор пригрозил нам потом работой",
        "куратор проверил нашу работу",
        "не давайте ему прав",
        "не давай ей доступ",
        "тебя скоро покусают шакалы",
        "вас покусают крысы",
        "не спрыгну с крыши",
        "доли наследства",
        "доли наркозависимых в статистике",
    ],
)
def test_unrelated_context(text: str) -> None:
    assert not _check(text).findings


@pytest.mark.parametrize(
    "text",
    [
        "БЛЯЯЯЯ ОН ТАКОЙ МИЛАХА",
        "бля, она классная",
        "чеблять",
        "бьять",
        "пмдорас",
        "сукпа",
    ],
)
def test_quiet_profanity(text: str) -> None:
    verdict = _check(text)
    assert {f.rule_id for f in verdict.findings} == {"tox_lexicon_solo"}
    assert verdict.action == VerdictAction.ALLOW


@pytest.mark.parametrize(
    "text",
    [
        "пшл нахуй",
        "пошлагахуй",
        "ятебяебала",
        "ты пмдорас",
        "ты шакал",
        "бля он мразь",
        "удали его или я тебя убью",
        "я удалю твой аккаунт",
        "не давайте ему прав, затравим его",
        "тебя покусают шакалы, а я тебя зарежу",
    ],
)
def test_directed_abuse_survives(text: str) -> None:
    verdict = _check(text)
    assert Category.TOXICITY in verdict.categories
    assert verdict.action == VerdictAction.BLOCK


@pytest.mark.parametrize("text", ["куратор работа оплата", "куратор работа в лс"])
def test_curator_with_offer(text: str) -> None:
    assert Category.RECRUITMENT in _check(text).categories


def test_drug_trade() -> None:
    verdict = _check("доли нарк")
    assert Category.RECRUITMENT in verdict.categories
    assert verdict.score >= 85 and verdict.action == VerdictAction.BLOCK


def test_self_harm_needs_help_not_punishment() -> None:
    verdict = _check("спрыгну с крыши")
    assert verdict.score >= 85 and verdict.no_punish
    assert verdict.action == VerdictAction.REVIEW
