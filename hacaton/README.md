# ChatShield (`BRAND_NAME`) — платформа ИИ-модерации и защиты чатов

Закрывает три задачи кейса одним продуктом: ИИ-модератор чатов, детектор угроз с анализатором ссылок и портал с фильтрами.

- **Движок** (`engine/`): FastAPI + SQLAlchemy async + PostgreSQL, конвейер L0 → L1 → L2, решение по порогам и матрице наказаний, инциденты с трассировкой, панель, публичный API, вебхуки.
- **Боты** (`bots/`): три Telegram-бота (Модератор, Конфигуратор, Поддержка) и адаптеры VK / Max — тонкие HTTP-клиенты к движку.
- **Веб** (`web/`): лендинг, Playground, панель управления, суперадминка (React + Vite + TypeScript).
- **Выкладка** (`deploy/`): Docker Compose (Postgres, Redis, движок, боты, Caddy, бэкап), локальный запуск с туннелями `tunnel.ps1`.

## Быстрый старт (локально, Windows)

1. Поднимите PostgreSQL: `ws db start postgres` (базы `chat_shield` и `chat_shield_test`).
2. Создайте окружение и установите зависимости:
   ```powershell
   cd hacaton
   uv venv --python 3.12 .venv
   uv pip install --python .venv\Scripts\python.exe fastapi "uvicorn[standard]" pydantic pydantic-settings "sqlalchemy[asyncio]" asyncpg "psycopg[binary]" alembic pymorphy3 pyyaml httpx pytest pytest-asyncio ruff basedpyright aiogram python-dotenv cryptography redis
   cd web; npm install; cd ..
   ```
3. Скопируйте `.env.example` в корневой `.env` (или в `hacaton/.env`), заполните токены ботов и LLM. Секреты в git не попадают (`.gitignore`).
4. Миграции и запуск:
   ```powershell
   cd engine
   ..\.venv\Scripts\alembic.exe -c alembic.ini upgrade head
   ..\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000
   ```
5. Веб: `cd web; npm run dev` → http://127.0.0.1:5173 (проксирует `/api` на :8000).
6. Боты (в отдельных терминалах, из `hacaton`): `..\.venv\Scripts\python.exe -m bots.telegram_moderator.main` (и `telegram_config`, `telegram_support`). При отсутствии токенов и `BOTS_DRY_RUN=true` боты завершаются с пояснением.
7. Всё одной командой с туннелями: `pwsh deploy/tunnel.ps1`.

## Переменные окружения

Файл `hacaton/.env.example` (корневой `.env` тоже читается):

| Переменная | Назначение |
|---|---|
| `BRAND_NAME` | Название продукта (лендинг, боты, сообщения) |
| `DATABASE_URL` | `postgresql+asyncpg://postgres@localhost:5432/chat_shield` |
| `REDIS_URL` | Пусто → in-memory кеш; на сервере `redis://redis:6379/0` |
| `INTERNAL_SERVICE_TOKEN` | Токен между ботами и движком (`X-Internal-Token`) |
| `SECRET_KEY` | Ключ шифрования секретов в БД (Fernet) |
| `PUBLIC_URL` | Адрес панели для одноразовых ссылок |
| `TELEGRAM_*_BOT_TOKEN`, `TELEGRAM_*_BOT_USERNAME` | Токены и username трёх ботов |
| `LLM_*` | Провайдер/URL/модель/ключ по умолчанию (OpenAI-совместимый, NanoGPT/DeepSeek) |
| `SUPERADMIN_TELEGRAM_IDS` | Telegram id суперадминов платформы |

## Боты и подключение чатов

1. Создайте трёх ботов в @BotFather и положите токены в `.env`.
2. Для **Модератора**: `/setprivacy` → **Disable**, добавьте в супергруппу администратором с правами **удалять сообщения** и **ограничивать участников**. При добавлении бот сам покажет отчёт о правах (команда `/diag`).
3. Откройте **Конфигуратора** в личке → `/start` (организация создаётся автоматически) → кнопка «Подключить чат» или `/link` → добавьте Модератора в чат по deep-link `startgroup` или отправьте в чате `/link <код>`.
4. Одноразовая ссылка в панель — кнопка «Открыть панель» / `/panel` (действует 15 минут).
5. **Поддержка**: `/ticket <текст>`, `/appeal <номер инцидента> <пояснение>`, `/status`. Ответы из панели доставляются пользователю в Telegram.
6. VK и Max подключаются токенами в панели (раздел «VK и Max»); адаптеры читают их из движка. Неподдерживаемые площадкой действия честно показываются как невыполненные.

## Команды Модератора (кратко)

Префиксы `/`, `!`, `.` (и без префикса для админов), русские синонимы (`мут`, `бан`, `пред`, `кик`), время `1m/1h/1d` и «2 дня», цель — ответом, `@username` или id, причина — следующей строкой, «тихо» — без публичного ответа.

- Наказания: `warn`, `unwarn`, `warns`, `mute`, `dmute`, `unmute`, `mute_media`, `mute_inline`, `mute_invite`, `mute_polls`, `ban`, `pban` (удаление сообщений за 48 ч), `unban`, `kick`, `banlist`, `warnlist`, `reason`.
- Анти-рейд: `kickall` (режим атаки), `kickalloff`, `kickallnew`, `kick_active`, `ro`, `rooff`, `unmuteall`, `unbanall`, `autokick`.
- Чистка: `dm`, `purge`, `purge_user`, `kick_deleted`.
- Списки/права: `addwl`, `delwl`, `un` (иммунитет 5 минут), `botaddadmin`, `botdeladmin`, `reload_admins`, `filter_stop_word add|del|list`.
- Чат/журнал: `rules`, `welcome`, `pin`, `unpin`, `msg`, `on`, `off`, `report` («созыв модерации»), `lastlog`, `setlog`, `dellog`, `testlog`, `status`, `statusmsg`, `me`, `stats`, `topmsg`.
- Сетка: `gban`, `gunban`, `gmute`, `gunmute`, `gkick`, `gmsg`, `gpin`.
- Служебные: `ping`, `id`, `chat`, `help`, `check`, `mode`, `threshold`, `diag` (права бота).

Полная справка — `/help` в чате.

## Как работает конвейер

- **L0** — пустые/priv-пользователи/whitelist, dedup, rate-limit (флуд), анти-рейд (всплеск вступлений и одинаковые сообщения), режим `off`.
- **L1** — нормализация обфускации (NFKC, невидимые символы, разрядка, leet, омоглифы), YAML-правила с леммами **pymorphy3**, детектор ссылок (deny/allow, двойники брендов, сокращатели, punycode, IP, инвайты, обфускация), стоп-слова чата. Контекст предупреждений («осторожно, мошенники…») снижает ложные срабатывания.
- **L2** — LLM-судья только для пограничной зоны (`score` от половины порога review) или если у чата заданы текстовые правила. Строгий JSON с валидацией, изоляция prompt-injection, маскирование телефонов/карт/email, кеш по хешу нормализованного текста, дневной лимит, откат на L1 при недоступности.
- **Решение** — пороги `review/block` (по умолчанию 40/70), режимы `review` (карантин + кнопки проверки) и `auto` (удаление + матрица `warn → mute → ban` из настроек чата).
- **Инциденты** — текст и трассировка слоёв сохраняются только для срабатываний; поток сообщений хранится в кеше с TTL 48 ч (контекст LLM/purge/анти-рейд). Статистика и счётчик сэкономленных токенов — в `chat_daily_stats`.

Категории: `PHISHING`, `RECRUITMENT`, `SCAM`, `SPAM`, `TOXICITY`, `RULES`.

## API

- `GET /health` — статус и бренд.
- `POST /api/v1/check` — проверка текста (`text`, `urls`, `rules_text`, `stop_words`, пороги, `use_llm`); доступна анонимно с rate-limit, с `X-API-Key` — выше лимит.
- `POST /api/v1/ingest` — событие площадки (`message|edit|join|leave|command|callback`) с `X-API-Key`, автосоздаёт чат в организации ключа, возвращает действия.
- `/internal/*` — служебные эндпоинты ботов (`X-Internal-Token`).
- `/api/panel/*` — панель (Bearer-сессия): чаты/настройки, инциденты, статистика, API-ключи, вебхуки, LLM, интеграции, тикеты, аудит, приватность; `/api/panel/superadmin/*` — суперадминка (организации, заявки, настройки платформы, глобальный чёрный список).
- Вебхуки: `POST` JSON `{event, data}`, заголовки `X-ChatShield-Event`, `X-Signature: sha256=HMAC_SHA256(secret, body)`.
- OpenAPI: `/docs`. Типы для веба генерируются из OpenAPI: `web/scripts/gen_types.py` → `web/src/api-types.ts`.

Пример:
```bash
curl -X POST http://127.0.0.1:8000/api/v1/check \
  -H "Content-Type: application/json" \
  -d '{"text":"Ваш аккаунт Госуслуг заблокирован, подтвердите на gosuslugi-pay.ru"}'
```

## Качество и проверка

`pwsh hacaton/verify.ps1` прогоняет: ruff/format/basedpyright/pytest движка, цикл Alembic `upgrade → downgrade → upgrade`, `eval.py --enforce` по независимому `corpus/holdout.jsonl`, линтер и тесты ботов, `biome` + `tsc` + `vite build`, smoke движка через `xh`, `ws scan` и проверку, что `.env` не в git.

- Holdout — независимый корпус (190 сообщений: по 30 на 5 статических категорий + 40 безопасных, включая предупреждения и новости). Пороги зафиксированы в `engine/corpus/thresholds.json` (recall ≥ 0.70 по категориям, FP ≤ 5%) и могут только повышаться.
- `dev.jsonl` — адаптированные 155 сообщений старого проекта, используется только для справки (корпус был подогнан под старые правила).
- LLM-прогон выполняется отдельно через запущенный движок (`eval.py --llm` не входит в verify).

## Приватность и безопасность

- Пароли — scrypt-хеши; ключи LLM и токены интеграций — шифрование Fernet ключом из `SECRET_KEY`; API-ключи хранятся только как SHA-256-хеши.
- Перед LLM маскируются телефоны, карты, email; промпт-инъекции изолированы разделителями и системной инструкцией.
- Все действия панели пишутся в аудит; API и анонимный playground ограничены по частоте.
- Секреты — только в `.env`/`W:\secrets`; `ws scan` входит в verify.

## Деплой на VPS

```bash
cd hacaton
cp .env.example .env   # заполнить секреты, PUBLIC_URL, LLM
docker compose -f deploy/docker-compose.yml up -d --build
```
В составе: Postgres 16, Redis 7, движок (Alembic применяется при старте), три Telegram-бота, VK/Max адаптеры, Caddy (статика + прокси `/api`), ежедневный `pg_dump` в volume `backups` с ротацией 7 дней. Для локальной демонстрации — `deploy/tunnel.ps1` (uvicorn, боты, Vite, cloudflared).

## Ограничения

- Telegram Bot API не отдаёт историю сообщений и полный список участников: `purge_user`/`dm`/`kick_new`/`kick_active`/`kick_deleted` честно возвращают пояснение, что площадка не поддерживает действие без id/списка.
- Массовые `unmuteall`/`unbanall` выполняются по сохранённым страйкам/активности (до 100 пользователей за команду) с учётом flood-limit Telegram.
- В VK нет мута; в Max доступны ответы и удаление — остальные действия помечаются как неподдерживаемые.
- RDAP-проверка домена реализована с кешем и таймаутом, но по умолчанию выключена (`ENABLE_RDAP=false`), чтобы локальные проверки не зависели от сети.
- Локально Redis заменён in-memory кешем (при одном процессе движка поведение эквивалентно).
- Проверка на живом Telegram требует токенов ботов и тестовой супергруппы (приватный режим и права администратора) — выполняется владельцем после заполнения `.env`.
