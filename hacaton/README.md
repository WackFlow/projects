# ChatShield (`BRAND_NAME`) — платформа ИИ-модерации и защиты чатов

Закрывает три задачи кейса одним продуктом: ИИ-модератор чатов, детектор угроз с анализатором ссылок и портал с фильтрами.

- **Движок** (`engine/`): FastAPI + SQLAlchemy async + PostgreSQL, конвейер L0 → L1 → L2, решение по порогам и матрице наказаний, инциденты с трассировкой, панель, публичный API, сетки чатов/gban, подписанные HMAC-вебхуки с журналом доставок.
- **Боты** (`bots/`): три Telegram-бота (Модератор, Конфигуратор, Поддержка) и адаптеры VK / Max — тонкие HTTP-клиенты к движку.
- **Веб** (`web/`): лендинг, Playground, панель управления, сетки чатов, вебхуки, суперадминка (React + Vite + TypeScript), отдельная статическая сборка витрины для Space (`web/dist-space`).
- **Выкладка**: Docker Compose (Postgres, Redis, движок, боты, Caddy) в корне `hacaton/`, локальный запуск с туннелями `deploy/tunnel.ps1`, инструкция в `DEPLOY.md`.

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
| `PUBLIC_BASE_URL` | Публичный HTTPS-адрес деплоя (приоритетнее `PUBLIC_URL`, добавляется в CORS) |
| `CORS_ORIGINS` | Разрешённые origin панели через запятую |
| `SPACE_ALLOWED_ORIGINS` | Доп. origin для витрины Space (через запятую, поддерживаются шаблоны `https://*.space.example`) |
| `ALLOWED_WEBHOOK_HOSTS` | Белый список доменов исходящих вебхуков (если задан — только они и поддомены) |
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

## Сетки чатов и gban

- **Сетка чатов** (`networks`) объединяет несколько подключённых Telegram-чатов и VK-сообществ одной организации. Управление — в консоли `/app/grids` или через `/api/panel/grids`: создание, переименование, изменение состава и удаление (чаты при удалении отвязываются).
- **Массовая политика**: `POST /api/panel/grids/{id}/apply-policy` применяет режим (`off`/`review`/`auto`), пороги `review_threshold`/`block_threshold`, `enabled_categories`, `custom_rules_text`, `rules_text`, `welcome_text`, `stop_words`, матрицу наказаний, `link_policy`, `antiraid`, `content_filters`, `face_control`, `join_requests` ко всем чатам сетки, увеличивает `policy_version` каждого чата и пишет `ActionExecution` (`grid_apply_policy`) и `AuditLog` (`grid.apply_policy`).
- **gban в рамках сетки/организации**: `/gban` в чате применяет блокировку к чатам своей сетки (если чат в сетке) либо всей организации, сохраняет `BlacklistEntry` со scope `network`/`org` и возвращает `target_chat_ids` для площадки; `/gunban` снимает запись. Кнопка «Забанить во всей сетке» в `/app/grids` создаёт `BlacklistEntry` (`scope=network`) и по одному `ActionExecution` (`ban`, pending-очередь бота) на каждый чат сетки с записью в `AuditLog` (`grid.gban`). Заблокированный пользователь автоматически получает `ban`/отклонение заявки при последующих событиях в чатах этой сетки/организации.
- **Приватность**: для gban и массовой политики хранятся только минимальные метаданные (id/username цели, причина маскируется перед внешними вызовами), без архива сообщений.

## Исходящие HMAC-вебхуки

- Настраиваются в `/app/webhooks` (или `/api/panel/webhooks`) на уровне **организации** или **сетки чатов** (`network_id`). Подписка на события: `incident` (инцидент), `antiraid` (анти-рейд/всплеск входов), `join_request` (решение по заявке на вход).
- **Секрет подписи только на запись**: принимается при создании/обновлении, хранится зашифрованным Fernet (`secret_enc`), наружу возвращается только `secret_configured`/маска и никогда не попадает в логи/аудит.
- **Подпись запроса**: `X-EasyContur-Signature: sha256=<hex>`, где `hex = HMAC_SHA256(secret, "<timestamp>." + raw_body)`, и заголовок `X-EasyContur-Timestamp` (unix-секунды, защита от replay). Также передаются `X-EasyContur-Event` и `X-EasyContur-Delivery`. Тело: JSON `{"event": "...", "data": {...}}`; ПДн в payload маскируются, секретные ключи вырезаются.
- **Доставка**: `httpx` с таймаутом 5с, `follow_redirects=False`, до 3 попыток с backoff 2с/10с; фоновый обработчик запускается каждые 2с. Каждая попытка фиксируется в `webhook_deliveries` (событие, хост, статус `pending/delivered/failed`, число попыток, HTTP-код, ошибка, время следующей попытки) с TTL 14 дней; успешная/финальная доставка очищает payload, журнал доступен в UI и `GET /api/panel/webhooks/{id}/deliveries`.
- **SSRF-защита**: разрешены только `http/https` на портах 80/443, без userinfo, только публичные хосты; блокируются `localhost`, частные/локальные сети (`127.0.0.0/8`, `10/8`, `172.16/12`, `192.168/16`, `169.254/16`, IPv6 local/private, metadata-хосты), односегментные и `.internal/.local/.lan` имена; DNS проверяется повторно перед отправкой. Если задан `ALLOWED_WEBHOOK_HOSTS`, разрешены только перечисленные домены и их поддомены.

## Витрина для Space

- Отдельная статическая сборка: `cd web; npm run build:space` → `web/dist-space/` (готовый `index.html` + `assets/`, `VITE_API_BASE_URL=https://easycontur.cloud-ip.cc`, относительные пути `base: "./"` и `HashRouter`, чтобы папка работала из любого статического хостинга). Содержимое `web/dist-space` можно загрузить на Space как витрину в один клик.
- **CORS движка**: укажите домен Space (или шаблон) в `SPACE_ALLOWED_ORIGINS`, например `SPACE_ALLOWED_ORIGINS=https://showcase.space.example,https://*.space.example`; production-origin `https://easycontur.cloud-ip.cc` сохраняется в CORS из `PUBLIC_BASE_URL`/`CORS_ORIGINS`. Проверка preflight: `curl -i -X OPTIONS https://easycontur.cloud-ip.cc/api/public/config -H 'Origin: https://<space-domain>' -H 'Access-Control-Request-Method: GET'`.

## API

- `GET /health` — статус и бренд.
- `POST /api/v1/check` — проверка текста (`text`, `urls`, `rules_text`, `stop_words`, пороги, `use_llm`); доступна анонимно с rate-limit, с `X-API-Key` — выше лимит.
- `POST /api/v1/ingest` — событие площадки (`message|edit|join|leave|command|callback`) с `X-API-Key`, автосоздаёт чат в организации ключа, возвращает действия.
- `/internal/*` — служебные эндпоинты ботов (`X-Internal-Token`).
- `/api/panel/*` — панель (Bearer-сессия): чаты/настройки, инциденты, статистика, API-ключи, вебхуки, LLM, интеграции, тикеты, аудит, приватность; `/api/panel/superadmin/*` — суперадминка (организации, заявки, настройки платформы, глобальный чёрный список).
- Сетки чатов `/api/panel/grids`: CRUD, `POST /api/panel/grids/{id}/apply-policy` (массовые пороги/режим/категории/правила для всех чатов сетки с записью `ActionExecution`), `POST /api/panel/grids/{id}/gban` и `/gunban`.
- Вебхуки `/api/panel/webhooks`: настройка на организацию или сетку, секрет только на запись, журнал доставок `/api/panel/webhooks/{id}/deliveries`.
- OpenAPI: `/docs`. Типы для веба генерируются из OpenAPI: `web/scripts/gen_types.py` → `web/src/api-types.ts`.

Пример:
```bash
curl -X POST http://127.0.0.1:8000/api/v1/check \
  -H "Content-Type: application/json" \
  -d '{"text":"Ваш аккаунт Госуслуг заблокирован, подтвердите на gosuslugi-pay.ru"}'
```

## Качество и проверка

`pwsh hacaton/verify.ps1` прогоняет: ruff/format/basedpyright/pytest движка (включая `test_stage8_engine.py`: сетки, gban, HMAC-вебхуки, SSRF, Space CORS), цикл Alembic `upgrade → downgrade → upgrade` с миграцией `0007_stage8`, `eval.py --enforce` по независимому `corpus/holdout.jsonl`, линтер и тесты ботов, `biome` + `tsc` + `vite build` + `build:space` с проверкой `web/dist-space`, smoke движка через `xh`, `ws scan` и проверку, что `.env` не в git.

- Holdout — независимый корпус (190 сообщений: по 30 на 5 статических категорий + 40 безопасных, включая предупреждения и новости). Пороги зафиксированы в `engine/corpus/thresholds.json` (recall ≥ 0.70 по категориям, FP ≤ 5%) и могут только повышаться.
- `dev.jsonl` — адаптированные 155 сообщений старого проекта, используется только для справки (корпус был подогнан под старые правила).
- LLM-прогон выполняется отдельно через запущенный движок (`eval.py --llm` не входит в verify).

## Приватность и безопасность

- Пароли — scrypt-хеши; ключи LLM, токены интеграций и секреты подписи вебхуков — шифрование Fernet ключом из `SECRET_KEY`; API-ключи хранятся только как SHA-256-хеши. Секреты вебхуков доступны только на запись и не возвращаются API/UI.
- Перед LLM и исходящими вебхуками маскируются телефоны, карты, email (ПДн); промпт-инъекции изолированы разделителями и системной инструкцией. Внешние HTTP-вызовы (LLM, аналитика, ссылки, вебхуки) ограничены allowlist/SSRF-проверкой, без редиректов и доступа к приватным сетям.
- Журнал доставок вебхуков хранит минимальные метаданные с TTL 14 дней (payload очищается после завершения доставки); история сообщений и досье пользователей не накапливаются.
- Все действия панели и сеток пишутся в аудит; API и анонимный playground ограничены по частоте.
- Секреты — только в `.env`/`W:\secrets`; `ws scan` входит в verify.

## Деплой на VPS

Инструкция: `DEPLOY.md`. Кратко:

```bash
cd hacaton
cp .env.example .env   # заполнить секреты, PUBLIC_BASE_URL, CORS_ORIGINS, SPACE_ALLOWED_ORIGINS, ALLOWED_WEBHOOK_HOSTS
docker compose up -d --build
docker compose ps
```

В составе **8 сервисов**: `postgres` 16, `redis` 7, `engine` (Alembic применяется при старте), `telegram_moderator`, `telegram_config`, `telegram_support`, `vk_adapter`, `caddy` (статика `web/dist` + прокси `/api` и `/health`, авто-HTTPS). Наружу открыты только `80/443` у `caddy`, `/internal/*` снаружи отдаёт `404`. Для локальной демонстрации — `deploy/tunnel.ps1`.

## Ограничения

- Telegram Bot API не отдаёт историю сообщений и полный список участников: `purge_user`/`dm`/`kick_new`/`kick_active`/`kick_deleted` честно возвращают пояснение, что площадка не поддерживает действие без id/списка.
- Массовые `unmuteall`/`unbanall` выполняются по сохранённым страйкам/активности (до 100 пользователей за команду) с учётом flood-limit Telegram.
- В VK нет мута; в Max доступны ответы и удаление — остальные действия помечаются как неподдерживаемые.
- RDAP-проверка домена реализована с кешем и таймаутом, но по умолчанию выключена (`ENABLE_RDAP=false`), чтобы локальные проверки не зависели от сети.
- Локально Redis заменён in-memory кешем (при одном процессе движка поведение эквивалентно).
- Проверка на живом Telegram требует токенов ботов и тестовой супергруппы (приватный режим и права администратора) — выполняется владельцем после заполнения `.env`.
