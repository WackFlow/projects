"""Обновление внешних открытых списков доменов и лексиконов.

Запуск вручную (не в runtime L1): python scripts/update_lists.py
Источники и лицензии фиксируются в data/SOURCES.md и data/licenses/.

Все GitHub-источники скачиваются по pinned commit SHA. Каждый файл пишется
атомарно (через временный файл и os.replace): при ошибке сети/парсинга
существующий файл не повреждается и остаётся прежним. При ненулевом коде
возврата успешно обновлённые независимые файлы сохранены, а упавшие —
не тронуты.
"""

from __future__ import annotations

import contextlib
import gzip
import hashlib
import io
import json
import os
import re
import sys
import tempfile
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path

import httpx

if isinstance(sys.stdout, io.TextIOWrapper):
    sys.stdout.reconfigure(encoding="utf-8")
if isinstance(sys.stderr, io.TextIOWrapper):
    sys.stderr.reconfigure(encoding="utf-8")

ENGINE_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ENGINE_ROOT / "data"
LEXICON_DIR = DATA_DIR / "lexicons"

# Pinned snapshots (commit SHA) for reproducible downloads.
PHISHDESTROY_SHA = "760502b589e3e8f2d58157bee1c9ca162e02a97d"
PHISHDESTROY_LIST = (
    f"https://raw.githubusercontent.com/phishdestroy/destroylist/{PHISHDESTROY_SHA}/list.txt"
)
PHISHDESTROY_ALLOW = (
    "https://raw.githubusercontent.com/phishdestroy/destroylist/"
    f"{PHISHDESTROY_SHA}/allow/allowlist.json"
)

PHISHING_DATABASE_SHA = "bafa969a5db5980e2b920b3fa07f4a7344554761"
PHISHING_DATABASE_LIST = (
    "https://raw.githubusercontent.com/Phishing-Database/Phishing.Database/"
    f"{PHISHING_DATABASE_SHA}/phishing-domains-ACTIVE.txt"
)

SHORTENERS_SHA = "49c02a749f492ba51f38e65c1b8ae24fa6860e0d"
SHORTENERS_LIST = (
    f"https://raw.githubusercontent.com/PeterDaveHello/url-shorteners/{SHORTENERS_SHA}/list"
)

SAFETEXT_SHA = "afe96c8053e577e7e1e3a2eb5c9503ac157efbb5"
SAFETEXT_RU = (
    "https://raw.githubusercontent.com/viddexa/safetext/"
    f"{SAFETEXT_SHA}/safetext/languages/ru/words.txt"
)
SAFETEXT_EN = (
    "https://raw.githubusercontent.com/viddexa/safetext/"
    f"{SAFETEXT_SHA}/safetext/languages/en/words.txt"
)

MAT_WORDS_SHA = "b9407185e26ff1c80593c3e7c9afb876fa3f43cd"
MAT_WORDS_RAW = (
    f"https://raw.githubusercontent.com/LEv145/mat-words/{MAT_WORDS_SHA}/data/raw_mat.txt"
)

KUDEP_SHA = "76fed44aacb5047702f0842a8ca9a2e8212b7f40"
KUDEP_OBSCENITY = (
    "https://raw.githubusercontent.com/kudep/rus_rule_based_insult_classifier/"
    f"{KUDEP_SHA}/rus_rule_based_insult_classifier/dataset/obscenity_words.json"
)

OOPSPAM_SHA = "8b1fcf7436ce295f3c51a0715a7e925ee7cb9d08"
OOPSPAM_RU = f"https://raw.githubusercontent.com/OOPSpam/spam-words/{OOPSPAM_SHA}/spam-words-RU.txt"
OOPSPAM_EN = f"https://raw.githubusercontent.com/OOPSpam/spam-words/{OOPSPAM_SHA}/spam-words-EN.txt"

LDNOOBW_SHA = "5faf2ba42d7b1c0977169ec3611df25a3c08eb13"
LDNOOBW_EN = (
    "https://raw.githubusercontent.com/"
    "LDNOOBW/List-of-Dirty-Naughty-Obscene-and-Otherwise-Bad-Words/"
    f"{LDNOOBW_SHA}/en"
)
LDNOOBW_RU = (
    "https://raw.githubusercontent.com/"
    "LDNOOBW/List-of-Dirty-Naughty-Obscene-and-Otherwise-Bad-Words/"
    f"{LDNOOBW_SHA}/ru"
)

GOOGLE_PROFANITY_SHA = "0ae3460863120bc671361b9403cc65d5f2075b89"
GOOGLE_PROFANITY_EN = (
    "https://raw.githubusercontent.com/coffee-and-fun/google-profanity-words/"
    f"{GOOGLE_PROFANITY_SHA}/data/en.txt"
)

DOMAIN_RE = re.compile(r"^[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?\.[a-z0-9-]{2,}$")
CYRILLIC_RE = re.compile(r"[а-яё]", re.IGNORECASE)
URL_HEADERS = {
    "User-Agent": "ChatShield-list-updater/1.1 (+https://github.com/WackFlow/projects)",
    "Accept": "text/plain, application/json;q=0.9, */*;q=0.5",
}

# Cyrillic -> Latin transliteration variants for RU lexicons.
TRANSLIT_SCHEMES: dict[str, dict[str, str]] = {
    "gost": {
        "а": "a",
        "б": "b",
        "в": "v",
        "г": "g",
        "д": "d",
        "е": "e",
        "ё": "yo",
        "ж": "zh",
        "з": "z",
        "и": "i",
        "й": "y",
        "к": "k",
        "л": "l",
        "м": "m",
        "н": "n",
        "о": "o",
        "п": "p",
        "р": "r",
        "с": "s",
        "т": "t",
        "у": "u",
        "ф": "f",
        "х": "kh",
        "ц": "ts",
        "ч": "ch",
        "ш": "sh",
        "щ": "shch",
        "ъ": "",
        "ы": "y",
        "ь": "",
        "э": "e",
        "ю": "yu",
        "я": "ya",
    },
    "simple": {
        "а": "a",
        "б": "b",
        "в": "v",
        "г": "g",
        "д": "d",
        "е": "e",
        "ё": "e",
        "ж": "zh",
        "з": "z",
        "и": "i",
        "й": "i",
        "к": "k",
        "л": "l",
        "м": "m",
        "н": "n",
        "о": "o",
        "п": "p",
        "р": "r",
        "с": "s",
        "т": "t",
        "у": "u",
        "ф": "f",
        "х": "h",
        "ц": "c",
        "ч": "ch",
        "ш": "sh",
        "щ": "sh",
        "ъ": "",
        "ы": "y",
        "ь": "",
        "э": "e",
        "ю": "u",
        "я": "a",
    },
    "alternate": {
        "а": "a",
        "б": "b",
        "в": "v",
        "г": "g",
        "д": "d",
        "е": "e",
        "ё": "jo",
        "ж": "zh",
        "з": "z",
        "и": "i",
        "й": "j",
        "к": "k",
        "л": "l",
        "м": "m",
        "н": "n",
        "о": "o",
        "п": "p",
        "р": "r",
        "с": "s",
        "т": "t",
        "у": "u",
        "ф": "f",
        "х": "h",
        "ц": "c",
        "ч": "ch",
        "ш": "sh",
        "щ": "sch",
        "ъ": "",
        "ы": "y",
        "ь": "",
        "э": "e",
        "ю": "ju",
        "я": "ja",
    },
}
# Physical RU keyboard layout typed with an English keyboard (e.g. сука -> cerf).
KEYBOARD_LAYOUT = {
    "й": "q",
    "ц": "w",
    "у": "e",
    "к": "r",
    "е": "t",
    "н": "y",
    "г": "u",
    "ш": "i",
    "щ": "o",
    "з": "p",
    "х": "[",
    "ъ": "]",
    "ф": "a",
    "ы": "s",
    "в": "d",
    "а": "f",
    "п": "g",
    "р": "h",
    "о": "j",
    "л": "k",
    "д": "l",
    "ж": ";",
    "э": "'",
    "я": "z",
    "ч": "x",
    "с": "c",
    "м": "v",
    "и": "b",
    "т": "n",
    "ь": "m",
    "б": ",",
    "ю": ".",
}
TRANSLIT_OK_RE = re.compile(r"[a-z0-9][a-z0-9\s'\-]*")
KEYBOARD_OK_RE = re.compile(r"[a-z0-9][a-z0-9 ]*")


def fetch_bytes(url: str, timeout: float = 60.0, retries: int = 2) -> bytes:
    last_error: Exception | None = None
    for attempt in range(retries + 1):
        try:
            response = httpx.get(
                url,
                headers=URL_HEADERS,
                timeout=timeout,
                follow_redirects=True,
            )
            response.raise_for_status()
            return response.content
        except Exception as exc:  # network / HTTP errors
            last_error = exc
            if attempt >= retries:
                break
    raise RuntimeError(f"не удалось загрузить {url}: {last_error}") from last_error


def fetch_text(url: str, timeout: float = 60.0) -> str:
    content = fetch_bytes(url, timeout=timeout)
    return content.decode("utf-8-sig", errors="replace")


def normalize_domain(value: str) -> str | None:
    domain = value.strip().lower().strip(".")
    if not domain or " " in domain or "/" in domain or "@" in domain:
        return None
    if domain.startswith("www."):
        domain = domain[4:]
    if not DOMAIN_RE.fullmatch(domain):
        return None
    if any(
        label.startswith("-") or label.endswith("-") or not label for label in domain.split(".")
    ):
        return None
    return domain


def _matches_allowlist(domain: str, allow: set[str]) -> bool:
    if not allow:
        return False
    parts = domain.split(".")
    return any(".".join(parts[index:]) in allow for index in range(len(parts)))


def _read_simple_lines(path: Path) -> list[str]:
    if not path.is_file():
        return []
    lines: list[str] = []
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if line and not line.startswith("#"):
            lines.append(line)
    return lines


def _atomic_write_bytes(target: Path, payload: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=".tmp",
        dir=target.parent,
    )
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp_name)
        raise


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _load_allow_domains() -> set[str]:
    allow_raw = json.loads(fetch_text(PHISHDESTROY_ALLOW))
    allow = {
        str(item).strip().lower().lstrip(".")
        for item in allow_raw
        if isinstance(item, str) and str(item).strip()
    }
    # Дополнительно уважаем локальный белый список движка.
    for line in _read_simple_lines(DATA_DIR / "links_allow.txt"):
        normalized = normalize_domain(line)
        if normalized is not None:
            allow.add(normalized)
    allow.discard("")
    return allow


def _collect_denied_domains(
    raw_lines: Iterable[str],
    allow: set[str],
) -> tuple[list[str], int]:
    raw_list = list(raw_lines)
    blocked: set[str] = set()
    for line in raw_list:
        domain = normalize_domain(line)
        if domain is None:
            continue
        if _matches_allowlist(domain, allow):
            continue
        blocked.add(domain)
    return sorted(blocked), len(raw_list)


def _write_gzip_domains(
    target: Path,
    ordered: list[str],
) -> tuple[bytes, bytes]:
    payload = ("\n".join(ordered) + "\n").encode("ascii")
    compressed = gzip.compress(payload, compresslevel=9, mtime=0)
    _atomic_write_bytes(target, compressed)
    return payload, compressed


def build_phishing_blocklist(now: str) -> dict[str, object]:
    allow = _load_allow_domains()
    raw_lines = fetch_text(PHISHDESTROY_LIST).splitlines()
    ordered, raw_count = _collect_denied_domains(raw_lines, allow)
    target = DATA_DIR / "links_deny_phishing.txt.gz"
    payload, compressed = _write_gzip_domains(target, ordered)
    return {
        "file": target.relative_to(DATA_DIR).as_posix(),
        "source": PHISHDESTROY_LIST,
        "sources": [PHISHDESTROY_LIST],
        "license": "MIT",
        "allow_source": PHISHDESTROY_ALLOW,
        "allow_local": "links_allow.txt",
        "updated_at": now,
        "raw_entries": raw_count,
        "allow_entries": len(allow),
        "entries": len(ordered),
        "bytes": len(compressed),
        "sha256": _sha256(payload),
        "file_sha256": _sha256(compressed),
    }


def build_phishing_extra_blocklist(now: str) -> dict[str, object]:
    allow = _load_allow_domains()
    raw_lines = fetch_text(PHISHING_DATABASE_LIST, timeout=120.0).splitlines()
    ordered, raw_count = _collect_denied_domains(raw_lines, allow)
    target = DATA_DIR / "links_deny_phishing_extra.txt.gz"
    payload, compressed = _write_gzip_domains(target, ordered)
    return {
        "file": target.relative_to(DATA_DIR).as_posix(),
        "source": PHISHING_DATABASE_LIST,
        "sources": [PHISHING_DATABASE_LIST],
        "license": "MIT",
        "allow_source": PHISHDESTROY_ALLOW,
        "allow_local": "links_allow.txt",
        "updated_at": now,
        "raw_entries": raw_count,
        "allow_entries": len(allow),
        "entries": len(ordered),
        "bytes": len(compressed),
        "sha256": _sha256(payload),
        "file_sha256": _sha256(compressed),
    }


def build_shorteners(now: str) -> dict[str, object]:
    raw_lines = fetch_text(SHORTENERS_LIST).splitlines()
    domains = sorted(
        {
            domain
            for line in raw_lines
            if not line.strip().startswith("#")
            for domain in [normalize_domain(line)]
            if domain is not None
        }
    )
    lines = [
        "# Source: https://github.com/PeterDaveHello/url-shorteners",
        f"# Pinned: {SHORTENERS_SHA}",
        "# License: CC-BY-SA-4.0 (see licenses/url-shorteners.LICENSE)",
        f"# Snapshot: {now}",
        *domains,
    ]
    payload = ("\n".join(lines) + "\n").encode("utf-8")
    target = DATA_DIR / "url_shorteners.txt"
    _atomic_write_bytes(target, payload)
    return {
        "file": target.relative_to(DATA_DIR).as_posix(),
        "source": SHORTENERS_LIST,
        "sources": [SHORTENERS_LIST],
        "license": "CC-BY-SA-4.0",
        "updated_at": now,
        "entries": len(domains),
        "bytes": len(payload),
        "sha256": _sha256(payload),
    }


def _write_lexicon(
    target: Path,
    header: Iterable[str],
    entries: Iterable[str],
) -> tuple[int, bytes]:
    lines = [*header]
    seen: set[str] = set()
    count = 0
    for entry in entries:
        cleaned = entry.strip()
        if not cleaned or cleaned.startswith("#"):
            continue
        if cleaned in seen:
            continue
        seen.add(cleaned)
        lines.append(cleaned)
        count += 1
    payload = ("\n".join(lines) + "\n").encode("utf-8")
    _atomic_write_bytes(target, payload)
    return count, payload


def build_profanity_lexicon(now: str) -> dict[str, object]:
    safetext = fetch_text(SAFETEXT_RU).splitlines()
    roots = fetch_text(MAT_WORDS_RAW).splitlines()
    suffixes: list[str] = []
    for root in roots:
        cleaned = root.strip().lower().replace("ё", "е")
        if len(cleaned) >= 3 and re.fullmatch(r"[а-яa-z-]+", cleaned):
            suffixes.append(cleaned + "*")
    target = LEXICON_DIR / "toxicity_profanity_ru.txt"
    count, payload = _write_lexicon(
        target,
        [
            "# Russian profanity lexicon",
            "# Source 1: https://github.com/viddexa/safetext (MIT, ru/words.txt)",
            f"# Pinned 1: {SAFETEXT_SHA}",
            "# Source 2: https://github.com/LEv145/mat-words (Unlicense, roots as prefix*)",
            f"# Pinned 2: {MAT_WORDS_SHA}",
            f"# Snapshot: {now}; lines with trailing * are matched as prefixes",
        ],
        [*safetext, *suffixes],
    )
    return {
        "file": target.relative_to(DATA_DIR).as_posix(),
        "source": [SAFETEXT_RU, MAT_WORDS_RAW],
        "sources": [SAFETEXT_RU, MAT_WORDS_RAW],
        "updated_at": now,
        "entries": count,
        "bytes": len(payload),
        "sha256": _sha256(payload),
    }


def build_english_profanity_lexicon(now: str) -> dict[str, object]:
    safetext = fetch_text(SAFETEXT_EN).splitlines()
    ldnoobw = fetch_text(LDNOOBW_EN).splitlines()
    google_profanity = fetch_text(GOOGLE_PROFANITY_EN).splitlines()
    target = LEXICON_DIR / "toxicity_profanity_en.txt"
    count, payload = _write_lexicon(
        target,
        [
            "# English profanity/insult lexicon",
            "# Source 1: https://github.com/viddexa/safetext (MIT, en/words.txt)",
            f"# Pinned 1: {SAFETEXT_SHA}",
            "# Source 2: https://github.com/LDNOOBW/"
            "List-of-Dirty-Naughty-Obscene-and-Otherwise-Bad-Words (CC-BY-4.0, en)",
            f"# Pinned 2: {LDNOOBW_SHA}",
            "# Source 3: https://github.com/coffee-and-fun/google-profanity-words "
            "(MIT, data/en.txt)",
            f"# Pinned 3: {GOOGLE_PROFANITY_SHA}",
            f"# Snapshot: {now}",
        ],
        [*safetext, *ldnoobw, *google_profanity],
    )
    return {
        "file": target.relative_to(DATA_DIR).as_posix(),
        "source": [SAFETEXT_EN, LDNOOBW_EN, GOOGLE_PROFANITY_EN],
        "sources": [SAFETEXT_EN, LDNOOBW_EN, GOOGLE_PROFANITY_EN],
        "updated_at": now,
        "entries": count,
        "bytes": len(payload),
        "sha256": _sha256(payload),
    }


def build_spam_lexicons(now: str) -> list[dict[str, object]]:
    results: list[dict[str, object]] = []
    for language, url in (("ru", OOPSPAM_RU), ("en", OOPSPAM_EN)):
        entries = fetch_text(url).splitlines()
        target = LEXICON_DIR / f"spam_words_{language}.txt"
        count, payload = _write_lexicon(
            target,
            [
                f"# Spam words ({language})",
                "# Source: https://github.com/OOPSpam/spam-words (MIT)",
                f"# Pinned: {OOPSPAM_SHA}",
                f"# Snapshot: {now}",
            ],
            entries,
        )
        results.append(
            {
                "file": target.relative_to(DATA_DIR).as_posix(),
                "source": url,
                "sources": [url],
                "updated_at": now,
                "entries": count,
                "bytes": len(payload),
                "sha256": _sha256(payload),
            }
        )
    return results


def build_insult_lexicon(now: str) -> dict[str, object]:
    entries = json.loads(fetch_text(KUDEP_OBSCENITY))
    words = [str(item) for item in entries if isinstance(item, str)]
    target = LEXICON_DIR / "toxicity_insults_ru.txt"
    count, payload = _write_lexicon(
        target,
        [
            "# Russian obscene/insult lexicon",
            "# Source: https://github.com/kudep/rus_rule_based_insult_classifier "
            "(Apache-2.0, obscenity_words.json)",
            f"# Pinned: {KUDEP_SHA}",
            f"# Snapshot: {now}",
        ],
        words,
    )
    return {
        "file": target.relative_to(DATA_DIR).as_posix(),
        "source": KUDEP_OBSCENITY,
        "sources": [KUDEP_OBSCENITY],
        "updated_at": now,
        "entries": count,
        "bytes": len(payload),
        "sha256": _sha256(payload),
    }


def _read_lexicon_entries(path: Path) -> list[str]:
    if not path.is_file():
        raise RuntimeError(f"лексикон не найден: {path}")
    return [
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]


def _transliterate(text: str, table: dict[str, str]) -> str:
    return "".join(table.get(char, char) for char in text.lower())


def _meaningful_translit(value: str, *, is_prefix: bool) -> bool:
    tokens = re.findall(r"[a-z0-9]+", value)
    if not tokens:
        return False
    if len(tokens) == 1:
        return len(tokens[0]) >= 3
    if is_prefix:
        return False
    return sum(len(token) for token in tokens) >= 4


def _iter_translit_variants(entries: Iterable[str]) -> Iterable[str]:
    for raw in entries:
        entry = raw.strip()
        if not entry or entry.startswith("#") or not CYRILLIC_RE.search(entry):
            continue
        is_prefix = entry.endswith("*")
        base = entry[:-1].strip() if is_prefix else entry
        if not base:
            continue
        for scheme_name, table in [*TRANSLIT_SCHEMES.items(), ("keyboard", KEYBOARD_LAYOUT)]:
            converted = _transliterate(base, table)
            converted = re.sub(r"\s+", " ", converted).strip()
            validator = KEYBOARD_OK_RE if scheme_name == "keyboard" else TRANSLIT_OK_RE
            if not converted or not validator.fullmatch(converted):
                continue
            if not re.search(r"[a-z]", converted):
                continue
            if not _meaningful_translit(converted, is_prefix=is_prefix):
                continue
            yield converted + ("*" if is_prefix else "")


def build_translit_lexicon(
    now: str,
    *,
    source_filename: str,
    target_filename: str,
    title: str,
    extra_source_url: str | None = None,
    extra_license: str | None = None,
) -> dict[str, object]:
    source_entries = _read_lexicon_entries(LEXICON_DIR / source_filename)
    variants = list(_iter_translit_variants(source_entries))
    extra_entries: list[str] = []
    if extra_source_url:
        extra_entries = fetch_text(extra_source_url).splitlines()
    header = [
        f"# {title} (generated from {source_filename})",
        f"# Generator: scripts/update_lists.py; schemes: "
        f"{', '.join([*TRANSLIT_SCHEMES, 'keyboard'])}",
        f"# Source: lexicons/{source_filename} (see data/SOURCES.md)",
    ]
    if extra_source_url:
        header.extend(
            [
                "# Source (CC-BY-4.0): https://github.com/LDNOOBW/"
                "List-of-Dirty-Naughty-Obscene-and-Otherwise-Bad-Words (ru)",
                f"# Pinned: {LDNOOBW_SHA}",
            ]
        )
    header.append(f"# Snapshot: {now}")
    target = LEXICON_DIR / target_filename
    count, payload = _write_lexicon(target, header, [*extra_entries, *variants])
    sources: list[str] = [f"lexicons/{source_filename} (derived)"]
    if extra_source_url:
        sources.append(extra_source_url)
    return {
        "file": target.relative_to(DATA_DIR).as_posix(),
        "source": sources,
        "sources": sources,
        "derived_from": source_filename,
        "schemes": [*TRANSLIT_SCHEMES, "keyboard"],
        "extra_license": extra_license,
        "updated_at": now,
        "entries": count,
        "bytes": len(payload),
        "sha256": _sha256(payload),
    }


Builder = Callable[[], list[dict[str, object]]]


def _single(builder: Callable[[], dict[str, object]]) -> Builder:
    return lambda: [builder()]


def main() -> int:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    LEXICON_DIR.mkdir(parents=True, exist_ok=True)
    now = datetime.now(UTC).replace(microsecond=0).isoformat()
    builders: list[tuple[str, Builder]] = [
        ("phishing", _single(lambda: build_phishing_blocklist(now))),
        ("phishing_extra", _single(lambda: build_phishing_extra_blocklist(now))),
        ("shorteners", _single(lambda: build_shorteners(now))),
        ("profanity_ru", _single(lambda: build_profanity_lexicon(now))),
        ("profanity_en", _single(lambda: build_english_profanity_lexicon(now))),
        ("insults_ru", _single(lambda: build_insult_lexicon(now))),
        ("spam", lambda: build_spam_lexicons(now)),
        (
            "translit_profanity_ru",
            _single(
                lambda: build_translit_lexicon(
                    now,
                    source_filename="toxicity_profanity_ru.txt",
                    target_filename="toxicity_profanity_ru_translit.txt",
                    title="Russian profanity transliteration lexicon",
                    extra_source_url=LDNOOBW_RU,
                    extra_license="CC-BY-4.0",
                )
            ),
        ),
        (
            "translit_insults_ru",
            _single(
                lambda: build_translit_lexicon(
                    now,
                    source_filename="toxicity_insults_ru.txt",
                    target_filename="toxicity_insults_ru_translit.txt",
                    title="Russian insults transliteration lexicon",
                )
            ),
        ),
        (
            "translit_spam_ru",
            _single(
                lambda: build_translit_lexicon(
                    now,
                    source_filename="spam_words_ru.txt",
                    target_filename="spam_words_ru_translit.txt",
                    title="Russian spam words transliteration lexicon",
                )
            ),
        ),
    ]
    results: list[dict[str, object]] = []
    exit_code = 0
    for name, builder in builders:
        try:
            results.extend(builder())
        except Exception as exc:
            exit_code = 1
            error = {
                "builder": name,
                "error": f"{type(exc).__name__}: {exc}",
                "existing_files_unchanged": True,
            }
            print(json.dumps(error, ensure_ascii=False), file=sys.stderr)
    for result in results:
        print(json.dumps(result, ensure_ascii=False))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
