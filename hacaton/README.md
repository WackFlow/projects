# EasyContur (`BRAND_NAME`): модерация и защита чатов

Закрывает три задачи кейса одним продуктом: ИИ-модератор чатов, детектор угроз с анализатором ссылок и портал с фильтрами.

- **Движок** (`engine/`): FastAPI + SQLAlchemy async + PostgreSQL, конвейер L0 → L1 → L2, решение по порогам и матрице наказаний, инциденты с трассировкой, панель, публичный API, сетки чатов/gban, подписанные HMAC-вебхуки с журналом доставок.
- **Интеграции**: три Telegram-бота (Модератор, Конфигуратор, Поддержка), VK Long Poll и Callback, профилированный Max webhook в движке.
- **Веб** (`web/`): лендинг, Playground, панель управления, сетки чатов, вебхуки, суперадминка (React + Vite + TypeScript), отдельная статическая сборка витрины для Space (`web/dist-space`).
- **Выкладка**: Docker Compose (Postgres, Redis, движок, боты, Caddy) в корне `hacaton/`, локальный запуск с туннелями `deploy/tunnel.ps1`, инструкция в `DEPLOY.md`.

## Документация

- [Подключение чатов и апелляции](docs/USER_GUIDE.md) · [демо](docs/DEMO_RUNBOOK.md) · [API и подписи](docs/API_GUIDE.md)
- [Архитектура](docs/ARCHITECTURE.md) · [данные и 152-ФЗ](docs/PRIVACY_152FZ.md) · [условия](docs/TERMS.md) · [SLA](docs/SLA.md) · [MIT](LICENSE)
- [Статус и ручная приёмка](STATE.md) · [деплой и бэкапы](DEPLOY.md) · [замеры](BENCH.md) · [изменения](CHANGELOG.md) · [правила разработки](AGENTS.md)
- [Обновление с 0008 и откат](docs/VPS_UPGRADE_RUNBOOK.md) · [Двухминутный показ и вопросы жюри](docs/PITCH_AND_QA.md)

## Быстрый старт (локально, Windows)

1. Поднимите PostgreSQL: `ws db start postgres`. Для разработки создайте отдельную пустую БД, например `createdb -h localhost -U postgres easycontur_dev`. Не используйте для неё имена БД верификации.
2. Создайте окружение и установите зависимости:
   ```powershell
   cd hacaton
   uv venv --python 3.12 .venv
    uv pip install --python .venv\Scripts\python.exe -r engine/requirements.lock -r engine/requirements-dev.lock
    cd web
    npm ci
    npx playwright install chromium
    cd ..
   ```
3. Только для нового стенда создайте `hacaton/.env` по `.env.example`, задайте локальный `DATABASE_URL`, собственные ключи шифрования и сервиса, локальные origin. Без внешних вызовов: `LLM_PROVIDER=disabled`, `BOTS_DRY_RUN=true`, токены пусты. Для локальных кешей оставьте оба Redis URL пустыми.
4. Миграции и запуск:
   ```powershell
   cd engine
    ..\.venv\Scripts\python.exe scripts/run_migrations.py
   ..\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000
   ```
5. Веб: `cd web; npm run dev` → http://127.0.0.1:5173 (проксирует `/api` на :8000).
6. Боты (в отдельных терминалах, из `hacaton`, только на согласованном стенде): `.\.venv\Scripts\python.exe -m bots.telegram_moderator.main` (и `telegram_config`, `telegram_support`). Не запускайте второй polling с тем же токеном.
7. Всё одной командой с туннелями: `pwsh deploy/tunnel.ps1`.

## Переменные окружения

Файл `hacaton/.env.example` (корневой `.env` тоже читается):

| Переменная | Назначение |
|---|---|
| `BRAND_NAME` | Название продукта (лендинг, боты, сообщения) |
| `DATABASE_URL` | Для локальной разработки: `postgresql+asyncpg://postgres@localhost:5432/easycontur_dev` |
| `REDIS_URL` | Основной кеш и лимиты; в Compose `redis://redis:6379/0`, AOF и volume |
| `CONTEXT_REDIS_URL`, `CONTEXT_CACHE_TTL_SECONDS` | Отдельный `redis://redis_context:6379/0` без AOF/save, TTL ключа 1800 с |
| `METRICS_TOKEN` | Задать для защиты внутреннего `/metrics`; пустое значение отключает проверку токена |
| `INTERNAL_SERVICE_TOKEN` | Токен между ботами и движком (`X-Internal-Token`) |
| `SECRET_KEY_RING`, `SECRET_KEY` | Кольцо Fernet через запятую, первый ключ для записи. При пустом кольце используется `SECRET_KEY` |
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
3. В личке **Конфигуратора** выполните `/start`, затем `/neworg`. Вход сам не создаёт организацию. По умолчанию нужна ручная модерация заявки. После одобрения получите код через `/link` и привяжите группу от имени её администратора.
4. Одноразовая ссылка в панель: кнопка «Открыть панель» / `/panel` (5 минут). Чтобы объединить организации с учётной записью по почте, привяжите Telegram в панели до первого входа через Telegram. Две самостоятельные учётные записи с сессиями автоматически не объединяются.
5. **Поддержка**: `/ticket <текст>`, `/appeal <номер инцидента> <пояснение>`, `/status`. Ответы из панели доставляются пользователю в Telegram.
6. VK подключается через интеграции организации. Для Max в движке есть `POST /api/v1/max/webhook`, проверка готовности настройки через `GET /api/v1/capabilities`. Профили `moderator` и `notify` позволяют ответы, `readonly` нет. Ввод рабочего токена и проверка после переключения трафика остаются за [оператором](DEPLOY.md).

## Команды Модератора (кратко)

Префиксы `/`, `!`, `.` (и без префикса для админов), русские синонимы (`мут`, `бан`, `пред`, `кик`), время `1m/1h/1d` и «2 дня», цель — ответом, `@username` или id, причина — следующей строкой, «тихо» — без публичного ответа.

- Наказания: `warn`, `unwarn`, `warns`, `mute`, `dmute`, `unmute`, `mute_media`, `mute_inline`, `mute_invite`, `mute_polls`, `ban`, `pban` (удаление сообщений за 48 ч), `unban`, `kick`, `banlist`, `warnlist`, `reason`.
- Анти-рейд: `kickall` (режим атаки), `kickalloff`, `kickallnew`, `kick_active`, `ro`, `rooff`, `unmuteall`, `unbanall`, `autokick`.
- Чистка: `dm`, `purge`, `purge_user`, `kick_deleted`.
- Списки/права: `addwl`, `delwl`, `un` (иммунитет 5 минут), `botaddadmin`, `botdeladmin`, `reload_admins`, `filter_stop_word add|del|list`.
- Чат/журнал: `rules`, `welcome`, `pin`, `unpin`, `msg`, `on`, `off`, `report` («созыв модерации»), `lastlog`, `setlog`, `dellog`, `testlog`, `status`, `statusmsg`, `me`, `stats`, `topmsg`.
- Сетка: `gban`, `gunban`, `gmute`, `gunmute`, `gkick`, `gmsg`, `gpin`.
- Служебные: `ping`, `id`, `chat`, `help`, `check`, `mode`, `threshold`, `diag` (права бота).

В группе с другими ботами используйте `/link@<имя_модератора> <код>` или `/ec_link <код>`. `/start` не подключает группу. Владелец группы может выполнить `/unlink`, владелец организации может отключить чат в панели (`POST /api/panel/chats/{chat_id}/unlink`). Для повторной привязки получите новый код.

Откройте личный чат с Модератором и нажмите «Старт», чтобы получать ответы на `/help` (`/ec_help`), `/diag` и другие служебные команды. Для `/rank` необходимы действующие права администратора Telegram и достаточный ранг в чате. Фильтры, пороги и действия находятся в «Правила и санкции».

## Как работает конвейер

- **L0** — пустые/priv-пользователи/whitelist, dedup, rate-limit (флуд), анти-рейд (всплеск вступлений и одинаковые сообщения), режим `off`.
- **L1** — нормализация обфускации (NFKC, невидимые символы, разрядка, leet, омоглифы), YAML-правила с леммами **pymorphy3**, детектор ссылок (deny/allow, двойники брендов, сокращатели, punycode, IP, инвайты, обфускация), стоп-слова чата. Контекст предупреждений («осторожно, мошенники…») снижает ложные срабатывания.
- **L2**: при необходимости FAST/STRONG, проверка схемы JSON, маскирование, кеш с учётом организации, чата, политики и контекста. При исчерпании бюджета или дедлайна остаётся локальная оценка или ручная проверка. Анонимный Playground не вызывает модель.
- **Решение** — пороги `review/block` (по умолчанию 40/70), режимы `review` (карантин + кнопки проверки) и `auto` (удаление + матрица `warn → mute → ban` из настроек чата).
- **Контекст**: маскированные фрагменты и хеши в ограниченных списках отдельного `redis_context` без записи на диск. TTL ключа 30 минут по умолчанию, обновляется при записи. Это не срок хранения инцидентов, аудита и других записей PostgreSQL. Статистика в `chat_daily_stats`.

Категории: `PHISHING`, `RECRUITMENT`, `SCAM`, `SPAM`, `TOXICITY`, `RULES`.

## Сетки чатов и gban

- **Сетка чатов** (`networks`) объединяет несколько подключённых Telegram-чатов и VK-сообществ одной организации. Управление — в консоли `/app/grids` или через `/api/panel/grids`: создание, переименование, изменение состава и удаление (чаты при удалении отвязываются).
- **Массовая политика**: `POST /api/panel/grids/{id}/apply-policy` применяет режим (`off`/`review`/`auto`), пороги `review_threshold`/`block_threshold`, `enabled_categories`, `custom_rules_text`, `rules_text`, `welcome_text`, `stop_words`, матрицу наказаний, `link_policy`, `antiraid`, `content_filters`, `face_control`, `join_requests` ко всем чатам сетки, увеличивает `policy_version` каждого чата и пишет `ActionExecution` (`grid_apply_policy`) и `AuditLog` (`grid.apply_policy`).
- **gban в рамках сетки/организации**: `/gban` в чате применяет блокировку к чатам своей сетки (если чат в сетке) либо всей организации, сохраняет `BlacklistEntry` со scope `network`/`org` и возвращает `target_chat_ids` для площадки; `/gunban` снимает запись. Кнопка «Забанить во всей сетке» в `/app/grids` создаёт `BlacklistEntry` (`scope=network`) и по одному `ActionExecution` (`ban`, pending-очередь бота) на каждый чат сетки с записью в `AuditLog` (`grid.gban`). Заблокированный пользователь автоматически получает `ban`/отклонение заявки при последующих событиях в чатах этой сетки/организации.
- **Приватность**: для gban и массовой политики хранятся только минимальные метаданные (id/username цели, причина маскируется перед внешними вызовами), без архива сообщений.

## Исходящие HMAC-вебхуки

- Настраиваются в `/app/webhooks` (или `/api/panel/webhooks`) на уровне **организации** или **сетки чатов** (`network_id`). Подписка на события: `incident` (инцидент), `antiraid` (анти-рейд/всплеск входов), `join_request` (решение по заявке на вход).
- **Секрет подписи только на запись**: принимается при создании/обновлении, хранится зашифрованным Fernet (`secret_enc`), наружу возвращается только `secret_configured`/маска и никогда не попадает в логи/аудит.
- **Подпись**: `schema_version: "1.0"`, `event`, `data`. HMAC-SHA256 покрывает timestamp, точку и исходные байты тела. Во время ротации возможна вторая подпись. Проверяйте время и повторную доставку по [руководству](docs/API_GUIDE.md).
- **Доставка**: до трёх попыток с паузами и случайным разбросом. В `webhook_deliveries` хранится запись доставки со счётчиком попыток. Рабочий payload очищается по завершении, но `payload_archive` остаётся для повторной отправки. Журнал доступен в UI и `GET /api/panel/webhooks/{id}/deliveries`.
- **SSRF-защита**: разрешены только `http/https` на портах 80/443, без userinfo, только публичные хосты; блокируются `localhost`, частные/локальные сети (`127.0.0.0/8`, `10/8`, `172.16/12`, `192.168/16`, `169.254/16`, IPv6 local/private, metadata-хосты), односегментные и `.internal/.local/.lan` имена; DNS проверяется повторно перед отправкой. Если задан `ALLOWED_WEBHOOK_HOSTS`, разрешены только перечисленные домены и их поддомены.

## Витрина для Space

- Отдельная статическая сборка: `cd web; npm run build:space` → `web/dist-space/` (готовый `index.html` + `assets/`, `VITE_API_BASE_URL=https://easycontur.cloud-ip.cc`, относительные пути `base: "./"` и `HashRouter`, чтобы папка работала из любого статического хостинга). Содержимое `web/dist-space` можно загрузить на Space как витрину в один клик.
- **CORS движка**: укажите домен Space (или шаблон) в `SPACE_ALLOWED_ORIGINS`, например `SPACE_ALLOWED_ORIGINS=https://showcase.space.example,https://*.space.example`; production-origin `https://easycontur.cloud-ip.cc` сохраняется в CORS из `PUBLIC_BASE_URL`/`CORS_ORIGINS`. Проверка preflight: `curl -i -X OPTIONS https://easycontur.cloud-ip.cc/api/public/config -H 'Origin: https://<space-domain>' -H 'Access-Control-Request-Method: GET'`.

## API

- `GET /health` — статус и бренд.
- `POST /api/v1/check` — проверка текста (`text`, `urls`, `rules_text`, `stop_words`, пороги, `use_llm`); доступна анонимно с rate-limit, с `X-API-Key` — выше лимит.
- `POST /api/v1/ingest` — событие площадки (`message|edit|join|leave|command|callback`) с `X-API-Key`, автосоздаёт чат в организации ключа, возвращает действия.
- `/internal/*` — служебные эндпоинты ботов (`X-Internal-Token`).
- `/api/panel/*`: сессия cookie с CSRF или Bearer, роли owner/admin/viewer. `/api/panel/superadmin/*` предназначен для суперадмина.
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

Из корня Git: `pwsh -NoProfile -File hacaton/verify.ps1`. Нужны PostgreSQL с клиентскими утилитами, Redis для E2E, Chromium, `xh` и `ws`. Скрипт пересоздаёт `chat_shield_verify` и `chat_shield_verify_cycle`. Цикл Alembic до `0019_byok`, Ruff, basedpyright, pytest, eval, Biome, tsc, обе сборки, API smoke, загрузка демоданных, зашифрованное восстановление, Playwright и скан репозитория обязательны. E2E принимает письма на одноразовом локальном SMTP-сервере. [Результаты](STATE.md).

- Holdout — независимый корпус (190 сообщений: по 30 на 5 статических категорий + 40 безопасных, включая предупреждения и новости). Пороги зафиксированы в `engine/corpus/thresholds.json` (recall ≥ 0.70 по категориям, FP ≤ 5%) и могут только повышаться.
- `dev.jsonl` — адаптированные 155 сообщений старого проекта, используется только для справки (корпус был подогнан под старые правила).
- `eval.py --enforce` проверяет локальные правила и имитацию L2. Реальный провайдер требует отдельной ручной проверки.

## Приватность и безопасность

- Пароли — scrypt-хеши; ключи LLM, токены интеграций и секреты подписи вебхуков — шифрование Fernet ключом из `SECRET_KEY`; API-ключи хранятся только как SHA-256-хеши. Секреты вебхуков доступны только на запись и не возвращаются API/UI.
- Перед LLM и исходящими вебхуками маскируются телефоны, карты, email (ПДн); промпт-инъекции изолированы разделителями и системной инструкцией. Внешние HTTP-вызовы (LLM, аналитика, ссылки, вебхуки) ограничены allowlist/SSRF-проверкой, без редиректов и доступа к приватным сетям.
- Сроки хранения инцидентов, метаданных и архивов доставок описаны в [матрице данных](docs/PRIVACY_152FZ.md).
- Все действия панели и сеток пишутся в аудит; API и анонимный playground ограничены по частоте.
- Секреты — только в `.env`/`W:\secrets`; `ws scan` входит в verify.

## Деплой на VPS

См. [DEPLOY.md](DEPLOY.md). В Compose девять долгоживущих сервисов и одноразовый `migrate`. `engine` ожидает успешной миграции. Caddy публикует 80/443, SPA, `/api/*`, `/health`, `/live`, `/ready`. Внешние `/internal/*` и `/metrics` возвращают 404.

## Ограничения

- Telegram Bot API не отдаёт историю сообщений и полный список участников: `purge_user`/`dm`/`kick_new`/`kick_active`/`kick_deleted` честно возвращают пояснение, что площадка не поддерживает действие без id/списка.
- Массовые `unmuteall`/`unbanall` выполняются по сохранённым страйкам/активности (до 100 пользователей за команду) с учётом flood-limit Telegram.
- В VK нет мута; в Max нет удаления, мута и бана.
- RDAP-проверка домена реализована с кешем и таймаутом, но по умолчанию выключена (`ENABLE_RDAP=false`), чтобы локальные проверки не зависели от сети.
- In-memory кеш не разделяется между процессами и не переживает рестарт.
- Проверка на живом Telegram требует токенов ботов и тестовой супергруппы (приватный режим и права администратора) — выполняется владельцем после заполнения `.env`.
