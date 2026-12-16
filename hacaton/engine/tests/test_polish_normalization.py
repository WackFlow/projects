import pytest

from app.pipeline.analyzer import analyze_l1
from app.pipeline.base import AnalysisInput, VerdictAction
from app.pipeline.normalize import has_obfuscation, latin_skeleton, normalize_text
from app.pipeline.tfidf_calibrated import extract_features, score_text


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Схeма мοдуля", "схема модуля"),
        ("\ufeffПро\u200bект\u202f\u2066API\u2069", "проект api"),
        ("CAFÉ nai\u0308ve Résumé", "cafe naive resume"),
        ("İndex", "index"),
        ("Йога и маи\u0306, ёлка", "йога и май, елка"),
    ],
)
def test_text_and_features(raw: str, expected: str) -> None:
    assert normalize_text(raw) == expected
    assert normalize_text(expected) == expected
    assert extract_features(raw) == extract_features(expected)
    assert score_text(raw) == score_text(expected)
    verdict = analyze_l1(AnalysisInput(raw)).verdict
    assert verdict is not None
    assert verdict.action == VerdictAction.ALLOW


def test_accent_equivalence_and_format_signals() -> None:
    assert latin_skeleton("İndex café май") == "index cafe may"
    assert not has_obfuscation("Cafe\u0301")
    assert has_obfuscation("Про\u200bект")
    assert has_obfuscation("Схeма")


def test_tfidf_uses_local_weights() -> None:
    score = score_text("The spam filter uses token classification")
    assert 0 < score < 0.5  # Missing weights return a neutral 0.5.
    assert score_text("The spam fílter uses token classification") == score


@pytest.mark.parametrize(
    "text",
    [
        "We use a bot to test spam detection",
        "Spam detection metrics are in the dashboard.",
        "The spam filter uses token classification",
        "Проверяем фильтр спама и фишинга",
    ],
)
def test_technical_discussion(text: str) -> None:
    result = analyze_l1(AnalysisInput(text))
    assert result.verdict is not None
    assert result.verdict.action == VerdictAction.ALLOW
    assert not result.findings


def test_technical_term_does_not_override_chat_policy() -> None:
    result = analyze_l1(AnalysisInput("Spam detection metrics", stop_words=["metrics"]))
    assert result.verdict is not None
    assert result.verdict.action != VerdictAction.ALLOW
