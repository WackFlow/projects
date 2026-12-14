"""Нормализация текста: снимает обфускацию (NFKC, zero-width, омоглифы, leet, разрядка)."""

from __future__ import annotations

import re
import unicodedata

CYRILLIC_RE = re.compile(r"[а-яё]")
LATIN_RE = re.compile(r"[a-z]")
TOKEN_RE = re.compile(r"\w+", re.UNICODE)
LETTER_SEPARATORS = " .-_*"
SPACED_LETTERS_RE = re.compile(r"(?<!\w)(?:[^\W\d_][ .\-_*]){2,}[^\W\d_](?!\w)", re.UNICODE)
REPEATS_RE = re.compile(r"(\w)\1{2,}", re.UNICODE)

LATIN_TO_CYRILLIC = str.maketrans(
    {
        "a": "а",
        "b": "в",
        "c": "с",
        "e": "е",
        "h": "н",
        "k": "к",
        "m": "м",
        "o": "о",
        "p": "р",
        "t": "т",
        "x": "х",
        "y": "у",
    }
)
CYRILLIC_TO_LATIN = str.maketrans(
    {
        "а": "a",
        "в": "b",
        "е": "e",
        "к": "k",
        "м": "m",
        "н": "h",
        "о": "o",
        "р": "p",
        "с": "c",
        "т": "t",
        "у": "y",
        "х": "x",
        "А": "A",
        "В": "B",
        "Е": "E",
        "К": "K",
        "М": "M",
        "Н": "H",
        "О": "O",
        "Р": "P",
        "С": "C",
        "Т": "T",
        "У": "Y",
        "Х": "X",
    }
)
LEET_CYRILLIC = str.maketrans({"0": "о", "1": "и", "3": "е", "4": "ч", "6": "б"})
LEET_LATIN = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t"})

BRACKET_DOT_RE = re.compile(r"\s*[\[({<]\s*[.。．]\s*[\])}>]\s*")
HXXP_RE = re.compile(r"\bhxxp(s?)", re.IGNORECASE)
SPACED_DOT_RE = re.compile(r"\s*(?:\.|\bdot\b|\bточка\b)\s*", re.IGNORECASE)
SPACED_SLASH_RE = re.compile(r"\s*/\s*")
INVITE_PLUS_SPACE_RE = re.compile(r"(?i:(t\.me|telegram\.me|telegram\.dog))/\+\s+(?=[\w-])")
IDEOGRAPHIC_DOTS = "。｡"


def strip_invisible(text: str) -> str:
    return "".join(ch for ch in text if unicodedata.category(ch) not in {"Cf", "Mn", "Me"})


def _scripts(token: str) -> tuple[int, int]:
    cyrillic = sum(1 for ch in token if "а" <= ch <= "я" or ch == "ё")
    latin = sum(1 for ch in token if "a" <= ch <= "z")
    return cyrillic, latin


def _decode_token(token: str) -> str:
    cyrillic, latin = _scripts(token)
    if not cyrillic and not latin:
        return token
    value = token
    if cyrillic and latin:
        if cyrillic >= latin:
            value = value.translate(LATIN_TO_CYRILLIC).translate(LEET_CYRILLIC)
        else:
            value = value.translate(CYRILLIC_TO_LATIN).translate(LEET_LATIN)
    elif cyrillic:
        value = value.translate(LEET_CYRILLIC)
    else:
        value = value.translate(LEET_LATIN)
    letters = sum(1 for ch in value if ch.isalpha())
    if letters < 2 or letters * 2 < len(value):
        return token
    return REPEATS_RE.sub(r"\1", value)


def _join_spaced_letters(text: str) -> str:
    return SPACED_LETTERS_RE.sub(
        lambda m: "".join(ch for ch in m.group(0) if ch not in LETTER_SEPARATORS), text
    )


def normalize_text(text: str) -> str:
    if not text:
        return ""
    value = unicodedata.normalize("NFKC", text)
    value = strip_invisible(value)
    value = value.casefold().replace("ё", "е")
    value = _join_spaced_letters(value)
    value = TOKEN_RE.sub(lambda m: _decode_token(m.group(0)), value)
    return re.sub(r"\s+", " ", value).strip()


def normalize_link_text(text: str, *, casefold: bool = True, translit: bool = True) -> str:
    if not text:
        return ""
    value = unicodedata.normalize("NFKC", text)
    value = strip_invisible(value)
    for dot in IDEOGRAPHIC_DOTS:
        value = value.replace(dot, ".")
    value = HXXP_RE.sub(lambda m: "http" + m.group(1), value)
    value = BRACKET_DOT_RE.sub(".", value)
    value = SPACED_DOT_RE.sub(".", value)
    value = SPACED_SLASH_RE.sub("/", value)
    value = INVITE_PLUS_SPACE_RE.sub(lambda m: f"{m.group(1)}/+", value)
    if casefold:
        value = value.casefold()
    return value.translate(CYRILLIC_TO_LATIN) if translit else value


def _looks_like_leet(token: str) -> bool:
    letters = sum(1 for ch in token if ch.isalpha())
    return letters >= 2 and bool(re.search(r"[^\W\d_]\d+[^\W\d_]", token, re.UNICODE))


def has_obfuscation(text: str) -> bool:
    if not text:
        return False
    if any(unicodedata.category(ch) in {"Cf", "Mn"} for ch in text):
        return True
    if BRACKET_DOT_RE.search(text) or HXXP_RE.search(text):
        return True
    if any(dot in text for dot in IDEOGRAPHIC_DOTS):
        return True
    if re.search(r"(?<!\S)[\w-]+\s+\.\s+[\w-]+", text, re.UNICODE):
        return True
    if SPACED_LETTERS_RE.search(text):
        return True
    for token in TOKEN_RE.findall(text):
        cyrillic, latin = _scripts(token)
        if cyrillic and latin:
            return True
        if _looks_like_leet(token):
            return True
    return False


def mask_pii(text: str) -> str:
    """Замаскировать телефоны, банковские карты и email перед отправкой в LLM."""
    value = re.sub(
        r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b",
        "[EMAIL]",
        text,
    )
    value = re.sub(r"(?<!\d)(?:\d[ -]?){16}(?!\d)", "[CARD]", value)
    value = re.sub(
        r"(?<!\d)(?:\+?7|8)[\s(-]?\d{3}[\s)-]?\d{3}[\s-]?\d{2}[\s-]?\d{2}(?!\d)", "[PHONE]", value
    )
    return value
