"""Загрузка правил из YAML и морфологический матчер на pymorphy3."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import pymorphy3
import yaml

from app.pipeline.base import Category, Finding, Severity, score_to_severity
from app.pipeline.normalize import normalize_text

RULES_DIR = Path(__file__).resolve().parents[2] / "data" / "rules"
TOKEN_RE = re.compile(r"[a-zа-я0-9*]+", re.UNICODE)
PUNCT_RE = re.compile(r"[^\w\s]", re.UNICODE)

WARNING_RE = re.compile(
    r"мошенник|осторожн|предупрежд|не переходи|не сообщай|не вводи|не скан|не открывай|"
    r"не верьте|не верь|не ведитесь|будьте бдительн|как распознать|признаки фишинг|"
    r"полици|новост|фейк|обман|украл[ии]|взломали|взломан|взломать|угнал[ии]|жалоб|"
    r"будьте осторожн|никому не|ни в коем случае|рассказал[иа]|памятк|инструкци|"
    r"сообщите взрослым",
    re.IGNORECASE,
)
SOLICIT_RE = re.compile(
    r"пиши|напиши|переходи|перейди|жми|вступай|регистрируйся|оставляй заявку|введи|скинь|"
    r"переведи|отправь|назови|продиктуй|скачай|установи|подпишись|заходи|"
    r"зарабатывай|присоединяйся|давай|нужен|нужны|ищем|требуется|"
    r"(сообщи|сообщите)\s+(мне\s+|нам\s+)?(код|данные|номер|cv|парол|смс|пин)",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class Rule:
    id: str
    category: Category
    title: str
    score: int
    explain: str
    match: Any
    enabled: bool = True
    detector: str = "rules"


class RuleError(ValueError):
    pass


@lru_cache(maxsize=1)
def get_morph() -> pymorphy3.MorphAnalyzer:
    return pymorphy3.MorphAnalyzer()


@lru_cache(maxsize=50000)
def word_forms(word: str) -> frozenset[str]:
    forms = {word}
    if word.isdigit():
        return frozenset(forms)
    morph = get_morph()
    for parse in morph.parse(word)[:4]:
        normal = parse.normal_form.replace("ё", "е")
        forms.add(normal)
        forms.add(parse.word.replace("ё", "е"))
        if parse.lexeme:
            stem = parse.inflect({"nomn", "sing"})
            if stem is not None:
                forms.add(stem.word.replace("ё", "е"))
    return frozenset(forms)


def stems_of(word: str) -> frozenset[str]:
    result: set[str] = set()
    for form in word_forms(word):
        for length in (5, 4):
            if len(form) >= length:
                result.add(form[:length])
    return frozenset(result)


def _token_lemmas(token: str) -> frozenset[str]:
    return word_forms(token)


def tokenize(normalized: str) -> list[str]:
    return [t for t in TOKEN_RE.findall(normalized) if t]


def _term_matches_token(token: str, term: str) -> bool:
    term = term.lower().replace("ё", "е")
    if term.endswith("*"):
        prefix = term[:-1]
        if len(prefix) < 3:
            return False
        return token.startswith(prefix) or any(f.startswith(prefix) for f in word_forms(token))
    forms = _token_lemmas(token)
    return term in forms or token == term


def _find_phrase(tokens: list[str], phrase: list[str], start: int = 0) -> list[int]:
    positions: list[int] = []
    if len(phrase) == 1:
        term = phrase[0]
        for i in range(start, len(tokens)):
            if _term_matches_token(tokens[i], term):
                positions.append(i)
        return positions
    length = len(phrase)
    for i in range(start, len(tokens) - length + 1):
        if all(_term_matches_token(tokens[i + k], phrase[k]) for k in range(length)):
            positions.append(i)
    return positions


def _as_expr(item: Any) -> dict[str, Any]:
    if isinstance(item, str):
        return {"term": item}
    if isinstance(item, list):
        return {"all": item}
    if isinstance(item, dict):
        return item
    raise RuleError(f"некорректное выражение правила: {item!r}")


class MatchContext:
    def __init__(self, text: str) -> None:
        self.raw = text
        self.normalized = normalize_text(text)
        self.tokens = tokenize(self.normalized)

    def match(self, expr: Any) -> bool:
        if isinstance(expr, str):
            expr = {"term": expr}
        if not isinstance(expr, dict):
            raise RuleError(f"некорректное выражение: {expr!r}")
        return self._evaluate(expr)

    def _evaluate(self, expr: dict[str, Any]) -> bool:
        if "term" in expr:
            phrase = tokenize(normalize_text(str(expr["term"])))
            return bool(phrase) and bool(_find_phrase(self.tokens, phrase))

        if "regex" in expr:
            try:
                pattern = str(expr["regex"])
                return re.search(pattern, self.normalized, re.IGNORECASE) is not None
            except re.error as exc:
                raise RuleError(f"regex {expr['regex']!r}: {exc}") from exc

        if "all" in expr:
            return all(self.match(_as_expr(item)) for item in expr["all"])

        if "any" in expr:
            return any(self.match(_as_expr(item)) for item in expr["any"])

        if "not" in expr:
            return not any(self.match(_as_expr(item)) for item in expr["not"])

        if "within" in expr:
            window = int(expr["within"])
            terms = [str(t) for t in expr.get("terms", [])]
            if not terms:
                return False
            phrases = [tokenize(normalize_text(t)) for t in terms]
            for start in range(0, len(self.tokens)):
                end = start + window
                window_tokens = self.tokens[start:end]
                if all(_find_phrase(window_tokens, phrase) for phrase in phrases if phrase):
                    return True
            return False

        if "near" in expr:
            distance = int(expr["near"])
            terms = [str(t) for t in expr.get("terms", [])]
            positions = [_find_phrase(self.tokens, tokenize(normalize_text(t))) for t in terms]
            if not terms or any(not p for p in positions):
                return False
            for pos in positions[0]:
                if all(any(abs(pos - other) <= distance for other in group) for group in positions):
                    return True
            return False

        raise RuleError(f"неизвестная операция в правиле: {sorted(expr)}")


def is_warning_context(text: str) -> bool:
    normalized = normalize_text(text)
    return bool(WARNING_RE.search(normalized)) and not bool(SOLICIT_RE.search(normalized))


def load_rules(rules_dir: Path | None = None) -> tuple[Rule, ...]:
    base = rules_dir or RULES_DIR
    rules: list[Rule] = []
    seen: set[str] = set()
    for path in sorted(base.glob("*.yaml")) + sorted(base.glob("*.yml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        entries: Iterable[dict[str, Any]] = data.get("rules", []) if isinstance(data, dict) else []
        for raw in entries:
            rule_id = str(raw["id"])
            if rule_id in seen:
                raise RuleError(f"дублирующийся id правила: {rule_id}")
            seen.add(rule_id)
            category = Category(str(raw["category"]))
            score = int(raw.get("score", 50))
            if not 0 <= score <= 100:
                raise RuleError(f"{rule_id}: score вне 0..100")
            rules.append(
                Rule(
                    id=rule_id,
                    category=category,
                    title=str(raw.get("title", rule_id)),
                    score=score,
                    explain=str(raw.get("explain", raw.get("title", ""))),
                    match=raw["match"],
                    enabled=bool(raw.get("enabled", True)),
                )
            )
    return tuple(rules)


@lru_cache(maxsize=1)
def default_rules() -> tuple[Rule, ...]:
    return load_rules()


def detect_rules(text: str, rules: tuple[Rule, ...] | None = None) -> list[Finding]:
    ctx = MatchContext(text)
    warning = is_warning_context(text)
    findings: list[Finding] = []
    for rule in rules if rules is not None else default_rules():
        if not rule.enabled:
            continue
        if ctx.match(rule.match):
            score = rule.score
            context = None
            if warning:
                score = max(1, int(score * 0.35))
                context = "warning"
            findings.append(
                Finding(
                    rule_id=rule.id,
                    title=rule.title,
                    category=rule.category,
                    severity=score_to_severity(score),
                    score=score,
                    detector="rules",
                    explain=rule.explain,
                    context=context,
                )
            )
    return findings


def detect_custom_stop_words(text: str, stop_words: list[str]) -> list[Finding]:
    if not stop_words:
        return []
    normalized = normalize_text(text)
    ctx = MatchContext(text)
    findings: list[Finding] = []
    for index, word in enumerate(stop_words):
        word = word.strip()
        if not word:
            continue
        phrase = tokenize(normalize_text(word))
        if phrase and _find_phrase(ctx.tokens, phrase):
            findings.append(
                Finding(
                    rule_id=f"chat_stop_word_{index}",
                    title="Стоп-слово чата",
                    category=Category.RULES,
                    severity=Severity.HIGH,
                    score=75,
                    detector="chat_rules",
                    explain=f"Сработало стоп-слово чата: {word}",
                    evidence=word,
                )
            )
    _ = normalized
    return findings
