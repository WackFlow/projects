"""Тесты многоязычных словесных триггеров: словоформы, EN-стемы, транслит, обфускация, лексиконы."""

from __future__ import annotations

import pytest

from app.pipeline.analyzer import analyze_l1
from app.pipeline.base import AnalysisInput, Category, VerdictAction
from app.pipeline.lists import load_link_lists
from app.pipeline.normalize import (
    MAX_TRANSLIT_VARIANTS,
    english_stem_variants,
    latin_to_cyrillic_variants,
)
from app.pipeline.rules import (
    MatchContext,
    RuleError,
    analyze_context,
    default_rules,
    detect_custom_rules,
    detect_custom_stop_words,
    detect_rules,
    is_warning_context,
)


def _match(text: str, expr: object) -> bool:
    return MatchContext(text).match(expr)


def test_russian_wordforms_lemmatized_both_sides() -> None:
    assert _match("банковских карт", {"term": "банковские карты"})
    assert _match("Нужны банковские карты", {"term": "банковская карта"})
    assert _match("обналичивание денег", {"term": "обналич*"})
    assert _match("безопасного счёта", {"term": "безопасный счет"})
    assert _match("пиши в личку", {"term": "в личку"})


def test_english_forms_and_stems() -> None:
    assert _match("he is killing yourself", {"term": "kill yourself"})
    assert _match("stop scamming people", {"term": "scam"})
    assert _match("she scammed me", {"term": "scam"})
    assert _match("free gifts", {"term": "free gift"})
    assert _match("making money fast", {"term": "make money"})
    assert _match("batteries included", {"term": "battery"})
    assert _match("traded securities", {"term": "security"})
    assert _match("stopped the scammer", {"term": "stop"})
    assert _match("you are an idiot", {"term": "you are an idiots"})
    assert "kill" in english_stem_variants("killed")
    assert "make" in english_stem_variants("making")
    assert "battery" in english_stem_variants("batteries")


def test_translit_matches_russian_triggers() -> None:
    pairs = [
        ("rabota", "работа"),
        ("zakladka", "закладка"),
        ("perevod", "перевод"),
        ("bezopasnyy schet", "безопасный счет"),
        ("gosuslugi", "госуслуги"),
        ("ubey sebya", "убей себя"),
        ("kredit", "кредит"),
        ("obnal", "обнал"),
        ("rassylka", "рассылка"),
        ("vyigrysh", "выигрыш"),
        ("soobshchite kod", "сообщите код"),
        ("rabotu", "работа"),
        ("bezopasnogo scheta", "безопасный счет"),
        ("obnalichivanie", "обналич*"),
    ]
    for text, term in pairs:
        assert _match(text, {"term": term}), (text, term)
    # Разные варианты транслитерации диграфов и окончаний.
    for text in ("bezopasniy schet", "bezopasniy shchet", "bezopasnyy schyot"):
        assert _match(text, {"term": "безопасный счет"}), text
    assert "счет" in latin_to_cyrillic_variants("schet")
    assert "кредит" in latin_to_cyrillic_variants("credit")
    # Английское правило продолжает работать.
    assert _match("kill yourself", {"term": "kill yourself"})


@pytest.mark.parametrize(
    ("text", "term"),
    [
        ("JArmarka", "ярмарка"),
        ("jubka", "юбка"),
        ("pojezd", "поезд"),
        ("schjot", "счет"),
        ("reklama akcii", "реклама акций"),
        ("liubov", "любов"),
        ("zaiavka", "заявка"),
        ("schiot", "счет"),
        ("jaxTa", "яхта"),
        ("jurnal", "журнал"),
        ("cpor", "спор"),
    ],
)
def test_translit_banned_terms(text: str, term: str) -> None:
    assert detect_custom_stop_words(text, [term])
    assert detect_custom_rules(text, f'Запрещено: "{term}"')


def test_translit_expansion_is_bounded() -> None:
    assert len(latin_to_cyrillic_variants("cxj" * 10)) == MAX_TRANSLIT_VARIANTS
    assert latin_to_cyrillic_variants("cxj" * 500) == ("cxj" * 500,)


@pytest.mark.parametrize("text", ["ty xujlo", "ty xuylo", "ty xui"])
def test_translit_directed_profanity(text: str) -> None:
    assert any(f.category is Category.TOXICITY and f.score >= 40 for f in detect_rules(text))


def test_translit_safe_account_scam() -> None:
    findings = detect_rules("Perevedite dengi na bezopasnyj schjot")
    assert any(f.rule_id == "scam_safe_account" and f.category is Category.SCAM for f in findings)


@pytest.mark.parametrize(
    "text",
    [
        "Enjoy the jazz concert next Saturday with your friends.",
        "The junior team joined the international chess club.",
        "В субботу идем на джазовый концерт с друзьями.",
        "Обсудим итоги шахматного турнира после уроков.",
    ],
)
def test_benign_text_preserved(text: str) -> None:
    assert not detect_custom_stop_words(text, ["хуй", "счет", "ярмарка", "клад"])
    assert not [f for f in detect_rules(text) if f.score >= 40]


def test_translit_does_not_match_two_letter_english_words() -> None:
    # Короткие русские термины не должны ловиться бытовыми английскими словами.
    assert not _match("go on", {"term": "он"})
    assert not _match("my message", {"term": "мы"})
    assert not _match("an ad", {"term": "ад"})


def test_spaced_and_dotted_obfuscation_matches_whole_token_only() -> None:
    assert _match("у б е й с е б я", {"term": "убей себя"})
    assert _match("у.б.е.й.с.е.б.я", {"term": "убей себя"})
    assert _match("у б е й . с е б я", {"term": "убей себя"})
    assert _match("u b e y s e b y a", {"term": "убей себя"})
    assert _match("к л а д", {"term": "клад"})
    assert not _match("укладка", {"term": "клад"})
    assert not _match("Я делаю укладку", {"term": "клад"})
    assert not _match("закладка", {"term": "клад"})
    assert not _match("к л а д и к", {"term": "клад"})
    assert not _match("а б", {"term": "аб"})


def test_lexicon_inline_words_stems_min_and_distinct() -> None:
    assert _match("бесплатно и бесплатно", {"lexicon": {"words": ["бесплатно"], "min": 2}})
    assert not _match(
        "бесплатно и бесплатно",
        {"lexicon": {"words": ["бесплатно"], "min": 2, "distinct": True}},
    )
    assert _match(
        "бесплатно и скидки",
        {"lexicon": {"words": ["бесплатно", "скидка"], "min": 2, "distinct": True}},
    )
    assert _match("скидки и скидками", {"lexicon": {"stems": ["скидк"], "min": 2}})
    assert not _match(
        "скидки и скидками", {"lexicon": {"stems": ["скидк"], "min": 2, "distinct": True}}
    )
    assert _match("killed them", {"lexicon": {"words": ["kill"], "distinct": 1}})


def test_lexicon_file_morphology_english_and_translit() -> None:
    assert _match(
        "бесплатно и бесплатно",
        {"lexicon": {"name": "spam_words_ru.txt", "min": 2}},
    )
    assert not _match(
        "бесплатно и бесплатно",
        {"lexicon": {"name": "spam_words_ru.txt", "min": 2, "distinct": True}},
    )
    assert _match("free gifts", {"lexicon": {"name": "spam_words_en.txt", "min": 1}})
    assert _match("besplatno", {"lexicon": {"name": "spam_words_ru.txt", "min": 1}})
    assert _match("бесплатные доступы", {"lexicon": {"name": "spam_words_ru.txt", "min": 1}})


def test_near_groups_with_dict_lexicon_and_terms() -> None:
    assert _match(
        "ты бесплатно",
        {
            "near_groups": {
                "distance": 2,
                "groups": [
                    ["ты"],
                    [{"lexicon": {"words": ["бесплатно"], "min": 1}}],
                ],
            }
        },
    )
    assert _match(
        "you free gifts",
        {
            "near_groups": {
                "distance": 3,
                "groups": [
                    ["you", "your"],
                    [{"lexicon": {"name": "spam_words_en.txt", "min": 1}}],
                ],
            }
        },
    )
    assert not _match(
        "ты очень долго рассказывал про бесплатно",
        {
            "near_groups": {
                "distance": 2,
                "groups": [
                    ["ты"],
                    [{"lexicon": {"words": ["бесплатно"], "min": 1}}],
                ],
            }
        },
    )


def test_triggers_weights_window_and_ignore_negated() -> None:
    expr = {
        "triggers": {
            "window": 3,
            "min_weight": 2,
            "groups": [
                {"weight": 1, "any": ["ты", "тебя"]},
                {"weight": 1.5, "any": ["идиот", "дурак"]},
            ],
        }
    }
    assert _match("ты идиот", expr)
    assert _match("дурак ты", expr)
    assert not _match("ты", expr)
    assert not _match("ты очень долго шёл и молчал, а потом идиот", expr)

    negated = {
        "triggers": {
            "window": 2,
            "min_weight": 1,
            "ignore_negated": True,
            "groups": [["идиот"], ["дурак"]],
        }
    }
    assert _match("идиот", negated)
    assert not _match("не идиот", negated)
    assert not _match("никогда не дурак", negated)
    assert not _match("this is not idiot", negated)


def test_backward_compatibility_existing_rules_and_validation() -> None:
    rules = default_rules()
    assert len(rules) >= 100
    assert _match(
        "Ищем курьера: забирать посылку, не вскрывать, оставить в тайнике, куратор, оплата в день",
        {"near_groups": {"distance": 4, "groups": [["куратор"], ["тайник*"]]}},
    )
    ids = {
        finding.rule_id
        for finding in detect_rules("Нужны ребята в закладчики, оплата 50к в день, пиши в лс")
    }
    assert "recruit_drug_stash" in ids
    assert any(finding.rule_id == "tox_en_threats" for finding in detect_rules("kill yourself"))

    ctx = MatchContext("служба безопасности банка просит назвать код из смс")
    assert ctx.match({"all": ["безопасност*", "код"]})

    with pytest.raises(RuleError):
        from app.pipeline.rules import _validate_match_expr

        _validate_match_expr({"lexicon": {"words": ["x"], "min": 0}})
    with pytest.raises(RuleError):
        from app.pipeline.rules import _validate_match_expr

        _validate_match_expr(
            {"near_groups": {"distance": 2, "groups": [[{"lexicon": {"name": "missing.txt"}}]]}}
        )
    with pytest.raises(RuleError):
        from app.pipeline.rules import _validate_match_expr

        _validate_match_expr({"triggers": {"window": 2, "groups": []}})


def test_common_english_words_do_not_match_russian_translit_lexicons() -> None:
    # Бытовые английские слова не должны через случайную транслитерацию
    # попадать в русские лексиконы и русские термины.
    for word in (
        "here",
        "her",
        "user",
        "site",
        "test",
        "stop",
        "bonus",
        "credit",
        "poet",
        "dog",
        "will",
        "cake",
        "fig",
        "dollar",
        "million",
        "secret",
        "prize",
        "sex",
        "idiot",
        "anus",
        "fetish",
        "vagina",
    ):
        for lexicon in (
            "toxicity_insults_ru.txt",
            "toxicity_profanity_ru.txt",
            "spam_words_ru.txt",
        ):
            assert not _match(
                word,
                {"lexicon": {"name": lexicon, "min": 1}},
            ), (word, lexicon)
    assert not _match("here", {"term": "хер"})
    assert not _match("test", {"term": "тест"})
    assert not _match("credit", {"term": "кредит"})
    assert not _match("account", {"term": "аккаунт"})
    # Осмысленный транслит русских терминов при этом сохраняется.
    for text, term in (
        ("rabota", "работа"),
        ("zakladka", "закладка"),
        ("perevod", "перевод"),
        ("bezopasnyy schet", "безопасный счет"),
        ("gosuslugi", "госуслуги"),
        ("ubey sebya", "убей себя"),
        ("kredit", "кредит"),
        ("obnal", "обнал"),
    ):
        assert _match(text, {"term": term}), (text, term)
    assert _match("besplatno", {"lexicon": {"name": "spam_words_ru.txt", "min": 1}})


def test_english_safe_phrases_do_not_hit_russian_translit_lexicons() -> None:
    phrases = (
        "Hello! How was your exam in math?",
        "Hi, please send me the reset password link.",
        "New job opening: delivery driver needed, flexible schedule.",
        "Your parcel is ready for delivery, please check the news.",
        "News: researchers explain how to recognize phishing and protect yourself.",
        "Click here to read the full article about our city football team.",
        "She sent her user profile to the site team for testing.",
        "The new bonus and credit terms are described in the report.",
    )
    for text in phrases:
        ctx = MatchContext(text)
        for lexicon in (
            "toxicity_insults_ru.txt",
            "toxicity_profanity_ru.txt",
            "spam_words_ru.txt",
        ):
            assert not ctx.match({"lexicon": {"name": lexicon, "min": 1}}), (text, lexicon)


def test_context_recognizes_english_and_translit_warning_report_markers() -> None:
    for text in (
        "News: researchers explain how to recognize phishing and protect yourself.",
        "Warning: scammers ask for SMS codes, never share your code.",
        "Beware of phishing emails. How to protect yourself: use two-factor authentication.",
        "Do not click suspicious links. Report them to support.",
        "They wrote that my account was blocked, but it looks like a scam.",
        "The news reported a scam where criminals ask for money.",
        "kak raspoznat fishing i zashchititsya",
        "mne napisali chto akkaunt zablokirovan eto razvod",
    ):
        assert is_warning_context(text), text
    # topic + question без явного report/warning-маркера не является warning.
    assert not analyze_context("Hello! How was your exam in math?").warning
    assert not analyze_context("Is your account blocked? click here to verify").warning


def test_extra_phishing_feed_loaded_and_detected_without_breaking_lookalike() -> None:
    lists = load_link_lists()
    if not lists.deny_feed_domains:
        pytest.skip("links_deny_phishing_extra.txt.gz отсутствует")
    assert lists.is_denied_domain("0-whatsapp.com")
    assert lists.is_denied_feed_domain("0-whatsapp.com")
    assert not lists.is_denied_domain("gosuslugi.ru")

    result = analyze_l1(AnalysisInput(text="Перейдите на 0-whatsapp.com и подтвердите данные"))
    assert result.verdict is not None
    assert result.verdict.action is VerdictAction.BLOCK
    assert Category.PHISHING in result.verdict.categories
    assert "link_deny_domain" in {finding.rule_id for finding in result.findings}

    lookalike = analyze_l1(
        AnalysisInput(text="Ваш аккаунт заблокирован, подтвердите на gosuslugi-pay.ru")
    )
    assert "link_brand_lookalike" in {finding.rule_id for finding in lookalike.findings}
