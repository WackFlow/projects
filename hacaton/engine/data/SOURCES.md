# Внешние источники данных L1

Списки загружаются в репозиторий снимками и обновляются вручную скриптом
`python scripts/update_lists.py` (не вызывается в runtime и в `verify.ps1`).
Все GitHub-источники скачиваются по pinned commit SHA; каждый файл пишется
атомарно, поэтому ошибка сети/парсинга не повреждает существующий снимок.
Тексты лицензий лежат в `licenses/`.

## Домены фишинга и фишинговых ссылок

- Файл: `links_deny_phishing.txt.gz` (214439 доменов, gzip 1374503 байт).
- Назначение: основной чёрный список доменов для `app/pipeline/lists.py`
  (`load_link_lists`), блокировка домена и его поддоменов с приоритетом
  локального белого списка `links_allow.txt`.
- Источник: PhishDestroy Destroylist, `list.txt` (MIT)
  — https://github.com/phishdestroy/destroylist, pinned
  `760502b589e3e8f2d58157bee1c9ca162e02a97d`; 240987 сырых строк,
  214439 валидных уникальных доменов после фильтра.
- Фильтр: нормализация ASCII-домена, удаление дублей, исключение доменов из
  `allow/allowlist.json` PhishDestroy (pinned тот же commit) и локального
  `links_allow.txt`.
- Снимок: 2026-12-14T19:51:47+00:00.
- sha256 нормализованного несжатого списка:
  `d511b7ddc3ea378997a06fb7577104dff580624bff1468fc46a91b29d965078e`.
- sha256 файла `links_deny_phishing.txt.gz`:
  `90cc7edd5570206ef266b1b433dc216a2170597beae3c09f3e8eb41447392bc1`.
- Лицензия: `licenses/phishdestroy-destroylist.LICENSE` (MIT).

### Дополнительный фишинг-фид (отдельный файл)

- Файл: `links_deny_phishing_extra.txt.gz` (364590 доменов, gzip 3386838 байт).
- Назначение: дополнительная база активных фишинговых доменов в том же
  формате «один домен в строке + gzip», подключённая в runtime как
  `LinkLists.deny_feed_domains` (читается потоково через `gzip` в
  `app/pipeline/lists.py`, кэшируется вместе с остальными списками).
  Хранится отдельным множеством, чтобы не перекрывать brand-lookalike
  эвристику: для доменов из фида сохраняются оба findings
  (`link_brand_lookalike` и `link_deny_domain`).
- Источник: Phishing-Database/Phishing.Database, `phishing-domains-ACTIVE.txt`
  (MIT) — https://github.com/Phishing-Database/Phishing.Database, pinned
  `bafa969a5db5980e2b920b3fa07f4a7344554761`; 393248 сырых строк,
  364590 валидных уникальных доменов после фильтра.
- Фильтр: нормализация ASCII-домена, удаление дублей, исключение доменов из
  `allow/allowlist.json` PhishDestroy и локального `links_allow.txt`.
- Снимок: 2026-12-14T19:51:47+00:00.
- sha256 нормализованного несжатого списка:
  `970c31c74d486563da3d06a2137be9d223214e0d9db5f835916162f9b0208ed8`.
- sha256 файла `links_deny_phishing_extra.txt.gz`:
  `755cab9884525edcec903e354a8b775abf19a385a37eb9794c4d7f3ee464a1df`.
- Лицензия: `licenses/phishing-database.LICENSE` (MIT).

## Сокращатели ссылок

- Файл: `url_shorteners.txt` (1454 домена, 12892 байт).
- Назначение: детектор сокращателей (`app/pipeline/links.py`).
- Источник: PeterDaveHello/url-shorteners, `list` (CC-BY-SA-4.0)
  — https://github.com/PeterDaveHello/url-shorteners, pinned
  `49c02a749f492ba51f38e65c1b8ae24fa6860e0d`.
- Снимок: 2026-12-14T19:51:47+00:00.
- sha256 файла:
  `d961e5ba615ae20edae4b66d28955d6c016400ded5513220dca06b6e70f02e71`.
- Лицензия и обязательная атрибуция: CC-BY-SA-4.0,
  `licenses/url-shorteners.LICENSE`; данные распространяются на условиях
  share-alike с указанием источника PeterDaveHello/url-shorteners.

## Русский мат и оскорбления

- Файлы:
  - `lexicons/toxicity_profanity_ru.txt` — 5044 записи, 108881 байт,
    sha256 `812010d9d44b23f61b1cea0a36b801bed6921dce3158ec443953974f18c972ee`.
  - `lexicons/toxicity_insults_ru.txt` — 3982 записи, 92730 байт,
    sha256 `3010313cf7b5d6309862aae09bb1d9545b0306b1047d49877abd225a5359b2b5`.
- Назначение: правила токсичности `toxicity_lexicon.yaml` и
  `toxicity_more.yaml` (мат и оскорбления на русском).
- Источники:
  - viddexa/safetext, `safetext/languages/ru/words.txt` (MIT),
    pinned `afe96c8053e577e7e1e3a2eb5c9503ac157efbb5`
    — https://github.com/viddexa/safetext.
  - LEv145/mat-words, `data/raw_mat.txt` (Unlicense), корни добавляются с `*`
    для префиксного матчинга, pinned `b9407185e26ff1c80593c3e7c9afb876fa3f43cd`
    — https://github.com/LEv145/mat-words.
  - kudep/rus_rule_based_insult_classifier, `obscenity_words.json` (Apache-2.0),
    pinned `76fed44aacb5047702f0842a8ca9a2e8212b7f40`
    — https://github.com/kudep/rus_rule_based_insult_classifier.
- Снимок: 2026-12-14T19:51:47+00:00.
- Лицензии: `licenses/safetext.LICENSE` (MIT),
  `licenses/mat-words.LICENSE` (Unlicense),
  `licenses/kudep-insult-classifier.LICENSE` (Apache-2.0).

## Английский мат, оскорбления и токсичность

- Файл: `lexicons/toxicity_profanity_en.txt` — 1066 записей, 9822 байта,
  sha256 `f70591e9292bfef067751abc60a45befbcf3b5ad7cc413bd0d1d181a2bd90f77`.
- Назначение: правила `toxicity_more.yaml` (`tox_lexicon_en_directed`,
  `tox_lexicon_en_solo`).
- Источники:
  - viddexa/safetext, `safetext/languages/en/words.txt` (MIT), pinned
    `afe96c8053e577e7e1e3a2eb5c9503ac157efbb5`
    — https://github.com/viddexa/safetext.
  - LDNOOBW/List-of-Dirty-Naughty-Obscene-and-Otherwise-Bad-Words, `en`
    (CC-BY-4.0), pinned `5faf2ba42d7b1c0977169ec3611df25a3c08eb13`
    — https://github.com/LDNOOBW/List-of-Dirty-Naughty-Obscene-and-Otherwise-Bad-Words.
    Атрибуция: Shutterstock / авторы LDNOOBW, лицензия CC-BY-4.0; список
    объединён и дедуплицирован с другими источниками.
  - coffee-and-fun/google-profanity-words, `data/en.txt` (MIT), pinned
    `0ae3460863120bc671361b9403cc65d5f2075b89`
    — https://github.com/coffee-and-fun/google-profanity-words.
- Снимок: 2026-12-14T19:51:47+00:00.
- Лицензии: `licenses/safetext.LICENSE` (MIT), `licenses/ldnoobw.LICENSE`
  (CC-BY-4.0), `licenses/google-profanity-words.LICENSE` (MIT).

## Спам-лексиконы

- Файлы:
  - `lexicons/spam_words_ru.txt` — 191 запись, 4422 байта,
    sha256 `f6be0e7ae08fac74ee22fb10a23f8404b46bb38c90643a296dc491a6ab339f9f`.
  - `lexicons/spam_words_en.txt` — 187 записей, 2633 байта,
    sha256 `60e0f5f3be2058068fa44c86c3445008df7bdfec24d3cdf566b838997e98a6f2`.
- Назначение: правила `spam_more.yaml` и `spam_more2.yaml`
  (`spam_lexicon_link`, `spam_lexicon_cta`, `spam_lexicon_dense`).
- Источник: OOPSpam/spam-words, `spam-words-RU.txt` и `spam-words-EN.txt`
  (MIT), pinned `8b1fcf7436ce295f3c51a0715a7e925ee7cb9d08`
  — https://github.com/OOPSpam/spam-words.
- Снимок: 2026-12-14T19:51:47+00:00.
- Лицензия: `licenses/oopsam-spam-words.LICENSE` (MIT).

## Транслит-лексиконы (кириллица → латиница)

Сгенерированы скриптом `scripts/update_lists.py` из русских лексиконов выше
без внешних зависимостей. Для каждой кириллической записи создаются варианты
по схемам: `gost` (ж→zh, х→kh, ц→ts, ч→ch, ш→sh, щ→shch, ю→yu, я→ya),
`simple` (ж→zh, х→h, ц→c, щ→sh, ю→u, я→a), `alternate`
(й→j, ё→jo, щ→sch, ю→ju, я→ja) и `keyboard` (русская раскладка ЙЦУКЕН,
набранная на QWERTY: например сука→cerf). Записи с `*` сохраняют префиксный
матчинг; короткие и неоднозначные варианты отфильтрованы.

- `lexicons/toxicity_profanity_ru_translit.txt` — 13313 записей, 163371 байт,
  sha256 `f24ae56756271beb4edf68f66cf55f6ebca1aeee5e1b495d88d6964c969160a2`.
  Назначение: транслитерированный мат для правил токсичности (кандидат для
  подключения в `toxicity_lexicon.yaml`/`toxicity_more.yaml`). Дополнительно
  включает LDNOOBW `ru` (CC-BY-4.0, pinned
  `5faf2ba42d7b1c0977169ec3611df25a3c08eb13`); атрибуция и лицензия —
  `licenses/ldnoobw.LICENSE`.
- `lexicons/toxicity_insults_ru_translit.txt` — 11317 записей, 143449 байт,
  sha256 `7a40656bc61a96a0a1d0bf36b0e490cdbf67aee6bbd719cdc685c38c6534bfb9`.
  Назначение: транслитерированные оскорбления/инвективы для правил
  токсичности.
- `lexicons/spam_words_ru_translit.txt` — 456 записей, 6099 байт,
  sha256 `6e71451967057c42a7f3c3569d83c396e8c3fbd6afdb2ef4c4519d1039f4634e`.
  Назначение: транслитерированные русские спам-фразы для правил спама.
- Лицензии производных файлов: исходные лексиконы распространяются под
  MIT/Unlicense/Apache-2.0 (safetext, mat-words, kudep, OOPSpam), а
  LDNOOBW-часть — под CC-BY-4.0 с атрибуцией выше.

## Ограничения

Списки — вспомогательный сигнал L1, а не единственный источник вердикта.
Домены из блэклиста не открываются и не проверяются сетевыми запросами;
совпадения учитываются локально вместе с белым списком и безопасным
контекстом (предупреждения, обсуждения, новости).
