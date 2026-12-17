# Деплой EasyContur на VPS (Ubuntu 24.04, Docker Compose + Caddy HTTPS)

Для обновления действующей установки `5ffb798` со схемой `0008_onboarding` используйте [регламент обновления](docs/VPS_UPGRADE_RUNBOOK.md) вместо обычного переключения версии. До миграции обязательны остановка записи и проверка восстановления. После смены схемы одного возврата образов недостаточно.

Снаружи доступны только 80/443 Caddy: статика из `/srv`, `/api/*`, `/health`, `/live`, `/ready`. Маршруты `/internal/*` и `/metrics` закрыты ответом 404. Не публикуйте порты БД, кешей и `engine`. TLS для `DOMAIN` получает Caddy.

## 1. Подготовка сервера

Подключитесь к серверу по SSH и установите Docker с Compose-плагином:

```bash
apt-get update
apt-get install -y ca-certificates curl gnupg ufw
curl -fsSL https://get.docker.com | sh
systemctl enable --now docker
docker --version
docker compose version
```

Настройте UFW (сначала SSH, чтобы не потерять доступ):

```bash
ufw allow 22/tcp
ufw allow 80/tcp
ufw allow 443/tcp
ufw --force enable
ufw status
```

DNS A-запись домена (`DOMAIN`, по умолчанию `easycontur.cloud-ip.cc`) должна указывать на IP сервера до первого запуска Caddy.

## 2. Код и `.env`

В примерах корень Git находится в `/opt/easycontur`, приложение в `/opt/easycontur/hacaton`. Для архива без Git перейдите сразу в каталог с `docker-compose.yml` и не выполняйте команды Git. Только на новом стенде создайте окружение:

```bash
cd /opt/easycontur/hacaton
umask 077
cp -n .env.example .env
chmod 600 .env
nano .env
```

Заполните в `.env`:

- `DOMAIN=easycontur.cloud-ip.cc`
- `PUBLIC_BASE_URL=https://easycontur.cloud-ip.cc` (используется для magic-ссылок входа, ссылок из Конфигуратора и CORS)
- `ACME_EMAIL=...` (email для Let's Encrypt)
- `POSTGRES_PASSWORD=...` — криптостойкий пароль (обязателен, без значения compose не запустится)
- `SECRET_KEY=...` — Fernet-ключ для шифрования секретов в БД (base64 urlsafe 32 байта)
- `JWT_SECRET=...` — отдельный криптостойкий секрет (на будущие JWT-токены)
- `INTERNAL_SERVICE_TOKEN=...` — криптостойкий токен внутреннего API (одинаковый у движка и ботов)
- `REDIS_URL=redis://redis:6379/0`
- `CONTEXT_REDIS_URL=redis://redis_context:6379/0`, `CONTEXT_CACHE_TTL_SECONDS=1800`
- `METRICS_TOKEN` задайте отдельно: при пустом значении внутренний `/metrics` не требует авторизации.
- До обновления настройте `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM`, `SMTP_USE_TLS`. Используйте STARTTLS и разрешённый отправитель. Без SMTP регистрация по почте не завершится, а восстановление по коду будет недоступно. Проверьте доставку на тестовый адрес до открытия трафика. Для подтверждения Telegram нужен работающий бот.
- Для первого запуска без внешних расходов `LLM_PROVIDER=disabled`. Не подключайте ключи организаций до согласования расходов. Укажите `MAX_ENABLED=false` до согласования интеграции. У ботов Compose принудительно задано `BOTS_DRY_RUN=false`: используйте выделенные токены и shadow в организации, не запускайте второй polling с тем же токеном.
- `BRAND_NAME=EasyContur`
- `TELEGRAM_MODERATOR_BOT_TOKEN=...`, `TELEGRAM_CONFIG_BOT_TOKEN=...`, `TELEGRAM_SUPPORT_BOT_TOKEN=...`
- `TELEGRAM_MODERATOR_BOT_USERNAME=EasyConturMod_bot`, `TELEGRAM_CONFIG_BOT_USERNAME=EasyContur_app`, `TELEGRAM_SUPPORT_BOT_USERNAME=EasyConturHelp_bot`
- `SUPERADMIN_TELEGRAM_IDS=...` (Telegram ID владельца/суперадмина, через запятую)
- `SPACE_ALLOWED_ORIGINS` по умолчанию в Compose: `https://*.sea-ailab.ru,http://localhost:*`. Пустое значение отключает эти шаблоны. Space использует Bearer в памяти вкладки без сторонних cookie; после перезагрузки нужен новый вход. Для записи через cookie нужны точный origin и CSRF.
- `ALLOWED_WEBHOOK_HOSTS=...` — опциональный белый список доменов исходящих вебхуков (если пусто — разрешены любые публичные хосты после SSRF-проверки)

Генерируйте независимые значения в менеджере секретов, не печатайте их в терминал. Для пароля PostgreSQL используйте URL-безопасный алфавит: Compose вставляет значение в DSN. Не генерируйте заново ключи при обновлении. Если задан `SECRET_KEY_RING`, первый ключ используется для записи. Сначала добавьте новый ключ перед старыми, проверьте `docker compose exec -T engine python scripts/rotate_secrets.py --dry-run` и только после резервного копирования согласуйте перешифрование. Не удаляйте старые ключи до проверки всех данных и архивов.

`.env` должен оставаться только на сервере с правами `600` и не попадать в образы (исключён `.dockerignore`) и в git.

### Wave 3: условия включения (рабочее дерево)

- Пересоберите движок и Telegram Модератор из одной ревизии с закреплёнными зависимостями, включая Pillow. Не открывайте `/internal/media-plan`, `/internal/events` и `/internal/protection/*` наружу. При недоступном плане бот пропускает загрузку.
- `MALWAREBAZAAR_AUTH_KEY` необязателен: запрос к `mb-api.abuse.ch` возможен и без заголовка. `VIRUSTOTAL_API_KEY` — резерв для `www.virustotal.com`, если нет зашифрованного ключа организации. Без обоих ключей VirusTotal пропускается. Согласуйте отправку SHA-256 и условия использования провайдеров. Кеш по провайдеру и хешу общий: 24 ч для вредоносного вердикта, 15 мин для отрицательного. Лимит VirusTotal на ключ — 4 запроса в минуту и 500 в сутки.
- Для Vision/STT требуются одобренная недемонстрационная организация, включённый ИИ, ключ и совместимые модели BYOK, [флаги чата](docs/API_GUIDE.md#панель-wave-3). До включения согласуйте получателя изображений и записей, сроки хранения и бюджет. Пустые переменные окружения не блокируют исходящую сеть. Не журналируйте тела внутренних запросов.
- Для ночного режима нужен работающий Модератор с правом ограничивать участников, для заявок — право приглашать пользователей. Цикл смены прав опрашивает движок примерно каждые 30 секунд. Перед остановкой, отвязкой или откатом выключите ночной режим и убедитесь, что Telegram восстановил права. Снимок в БД сам по себе не восстанавливает их.

## 3. Запуск стека

```bash
set -eu
cd /opt/easycontur/hacaton
docker compose config -q
docker compose up -d --build --wait --wait-timeout 240
docker compose ps -a
```

Нужен актуальный Docker Compose v2 с `--wait`. Десять сервисов: PostgreSQL 16, два Redis 7, одноразовый `migrate`, `engine`, три Telegram-бота, `vk_adapter` и `caddy`. `migrate` запускает `scripts/run_migrations.py` под advisory lock и должен завершиться с кодом 0. `engine` ждёт обеих кеш-служб, БД и миграций. Его healthcheck использует `/ready`, не `/health`. Убедитесь, что старые polling-процессы выключены.

## 4. Логи и проверка

```bash
docker compose ps
docker compose logs -f --tail=100 engine caddy
docker compose logs --tail=100 telegram_moderator telegram_config telegram_support vk_adapter postgres redis
```

Проверка HTTPS и закрытого internal API снаружи:

```bash
curl -fsS https://easycontur.cloud-ip.cc/health
curl -fsS https://easycontur.cloud-ip.cc/live
curl -fsS https://easycontur.cloud-ip.cc/ready
curl -i https://easycontur.cloud-ip.cc/metrics
curl -i https://easycontur.cloud-ip.cc/internal/events
curl -fsS https://easycontur.cloud-ip.cc/api/public/config
```

Ожидается: `/health` → JSON `{"status":"ok","database":"ok",...}`, `/internal/events` → `404`, `/api/public/config` → JSON с `brand_name: "EasyContur"`. Caddy должен получить сертификат автоматически (смотрите `docker compose logs caddy`).

Проверка ботов: в логах `telegram_moderator` и `telegram_config` нет ошибок авторизации/сети, polling запущен; контейнеры в состоянии `Up`. В Telegram проверьте `@EasyContur_app` (`/start`, `/panel`, `/link`, `/code`) и `@EasyConturMod_bot` в тестовой супергруппе (privacy mode у Модератора должен быть Disabled в BotFather, бот — администратор с правами удалять сообщения и ограничивать участников).

## 5. Проверка `RedisCache` на живом Redis

`engine` получает `REDIS_URL=redis://redis:6379/0` из compose. Убедитесь, что используется именно `RedisCache` и ключи появляются в Redis:

```bash
docker compose exec -T engine python -c "from app.cache.base import get_cache, RedisCache; c = get_cache(); print(type(c).__name__, isinstance(c, RedisCache))"
curl -fsS https://easycontur.cloud-ip.cc/health >/dev/null
curl -fsS -X POST https://easycontur.cloud-ip.cc/api/v1/check \
  -H 'Content-Type: application/json' \
  -d '{"text":"Срочно! Аккаунт заблокирован, подтвердите данные на gosuslugi-pay.ru","use_llm":false}' >/dev/null
docker compose exec -T redis redis-cli DBSIZE
docker compose exec -T redis redis-cli CONFIG GET appendonly
docker compose exec -T redis_context redis-cli CONFIG GET appendonly save
```

Ожидается `RedisCache True` и ненулевой `DBSIZE` (ключи rate-limit/кеша). Для персистентности Redis включён AOF (`--appendonly yes`) и volume `redis_data`.

Маскированные фрагменты и хеши хранятся отдельно в `redis_context` (`appendonly=no`, `save` пуст, без постоянного тома Compose). TTL ключа 1800 с (30 минут) по умолчанию обновляется при записи. Не направляйте контекст в основной Redis с AOF и не включайте его в резервные копии. `/ready` проверяет только основной Redis. Проверка отдельного подключения:

```bash
docker compose exec -T engine python -c 'import asyncio; from app.cache.base import get_context_cache, RedisCache; c=get_context_cache(); assert isinstance(c, RedisCache) and asyncio.run(c.health())'
```

## 6. Бэкап PostgreSQL

### Проверка с шифрованием

На изолированном хосте с зависимостями engine, `pg_dump` и `psql` версии сервера
или новее используйте остановленную для записи копию БД. Передайте `DATABASE_URL`
и отдельный Fernet-ключ `BACKUP_ENCRYPTION_KEY` из хранилища секретов, не в аргументах.
Нужны доступ к служебной БД `postgres` и право `CREATEDB`, не выдавайте их приложению.

```sh
umask 077
: "${DATABASE_URL:?}" "${BACKUP_ENCRYPTION_KEY:?}"
python engine/scripts/verify_backup_restore.py --backup-file "/var/backups/easycontur/$(date -u +%Y%m%dT%H%M%SZ).sql.fernet"
```

Принимайте копию только при коде 0, `ok: true` и `encrypted: true`. Скрипт заново
читает файл, расшифровывает в памяти, восстанавливает в новую БД на том же сервере,
сверяет колонки, таблицы, число строк и Alembic, затем удаляет проверочную БД.
Для осмотра используйте `--keep-restore` и удалите эту БД после проверки.
Без `--backup-file` файл временный, без ключа SQL не шифруется. Дамп должен
помещаться в память с запасом на шифрование. Ключ храните отдельно от копий;
проверяйте доступность обеих частей при учениях по восстановлению.

### Восстановление сохранённой копии

Для учений подготовьте **отдельный изолированный PostgreSQL без внешних интеграций** и пустую БД `easycontur_restore_drill`. Не запускайте потребителей очередей. В Bash на хосте с `cryptography` передайте путь `BACKUP_FILE`, ключ и параметры подключения libpq через защищённое окружение. Не подключайтесь к рабочему кластеру.

```bash
set -euo pipefail
: "${PGHOST:?}" "${PGUSER:?}" "${BACKUP_FILE:?}" "${BACKUP_ENCRYPTION_KEY:?}"
python -c 'import os,sys; from cryptography.fernet import Fernet; sys.stdout.buffer.write(Fernet(os.environ["BACKUP_ENCRYPTION_KEY"]).decrypt(sys.stdin.buffer.read()))' < "$BACKUP_FILE" \
  | psql -X -v ON_ERROR_STOP=1 -d easycontur_restore_drill
psql -X -v ON_ERROR_STOP=1 -d easycontur_restore_drill -c 'SELECT version_num FROM alembic_version;'
```

Сверьте версию с датой копии, таблицы и контрольные количества строк с протоколом бэкапа. На ошибке не используйте частично восстановленную БД. Настройте регулярные зашифрованные копии вне VPS, срок хранения и уведомления о сбоях согласно согласованным RPO/RTO. Сжатие gzip не заменяет шифрование.

## 7. Обновление и обслуживание

Только после публикации согласованной версии в `origin/main`. До начала назначьте окно работ, проверьте восстанавливаемую копию и зафиксируйте старый SHA и образы. Остановите входящий трафик на внешнем балансировщике, если он есть. Значения ниже для стандартного домена. На сервере задайте `RELEASE` равным полному одобренному SHA из Git, не тегу `latest`.

```bash
set -eu
cd /opt/easycontur/hacaton
test "$(git branch --show-current)" = main
test -z "$(git status --porcelain)"
git fetch origin main
test "$(git rev-parse FETCH_HEAD)" = "${RELEASE:?}"
git merge --ff-only FETCH_HEAD
test "$(git rev-parse HEAD)" = "$RELEASE"
docker compose config -q
docker compose build engine caddy
docker compose stop caddy telegram_moderator telegram_config telegram_support vk_adapter engine
docker compose up -d --wait --wait-timeout 240
docker compose ps -a
docker compose exec -T engine alembic current
curl -fsS https://easycontur.cloud-ip.cc/ready
test "$(curl -sS -o /dev/null -w '%{http_code}' https://easycontur.cloud-ip.cc/internal/events)" = 404
test "$(curl -sS -o /dev/null -w '%{http_code}' https://easycontur.cloud-ip.cc/metrics)" = 404
```

Для Wave 3 проверьте `0023_trust`, `ready=true`, `checks.redis.mode=redis`, затем пункты 4 и 5. Если миграция не завершилась с кодом 0, не открывайте трафик: проверьте `docker compose logs --tail=80 migrate` локально. Верните прежние образы только при совместимой схеме. Иначе восстановите проверенную копию в отдельном кластере, согласуйте потерю новых записей и переключение. Не выполняйте `downgrade base` или `down -v` на VPS.

Порядок Wave 2: `0016_chat_ranks` → `0017_auth_otp` → `0018_panel_access` → `0019_byok`. Далее Wave 3: `0020_advanced` (правила) → `0021_antivirus` (ключ организации и кеш вердиктов) → `0022_protection` (снимок ночных прав) → `0023_trust` (счётчик чистых сообщений). Старый регламент обновления с `0008` заканчивается на `0016`, не используйте его проверку head для Wave 3. Обратный переход возвращает схему, но не сохраняет новые данные в удаляемых полях и таблицах. До обновления проверьте восстановление резервной копии и доступность ключей шифрования.

### Max после переключения

Отдельного контейнера Max нет. Задайте `MAX_ENABLED=true`, непустой `MAX_WEBHOOK_SECRET`, `MAX_PROFILE=readonly` и доверенный HTTPS-адрес `MAX_API_BASE_URL`. Укажите токен в панели организации или задайте резервный `MAX_BOT_TOKEN`. Пересоздайте `engine`. Публичная матрица `GET /api/v1/capabilities` показывает серверную конфигурацию, не права в чате.

Зарегистрируйте `POST /api/v1/max/webhook?org_id=<id>` только для одобренной недемонстрационной организации. На доверенном шлюзе зафиксируйте источник и организацию: общий секрет не разграничивает клиентов. Проверьте 403 с неверным секретом, затем синтетическое событие с `X-Max-Bot-Api-Secret` без ответа в чат. Без секрета обработчик возвращает 503. После проверки `notify` разрешает ответы, `moderator` также разрешает удаление при наличии прав. Проверьте журнал попыток на тестовом чате. Мут и бан не поддерживаются.

## 8. Сетки чатов, вебхуки и витрина Space

- Схема `0015_integrations` включает журнал и архив повторов `webhook_deliveries`. Ключи HMAC зашифрованы. Перед сменой ключа проверьте приём обеих подписей по [руководству API](docs/API_GUIDE.md).
- **Витрина для Space**: соберите статический бандл локально и загрузите содержимое `web/dist-space` на Space:
  ```bash
  cd hacaton/web
  npm run build:space
  ```
  В `web/dist-space/index.html` и бандле зашит `VITE_API_BASE_URL=https://easycontur.cloud-ip.cc`, пути относительные (`base: "./"`), роутинг `HashRouter`. Домен Space добавьте в `SPACE_ALLOWED_ORIGINS` в `.env` на сервере и перезапустите `engine` (`docker compose up -d engine`).
- **Проверка CORS** (должен вернуться `access-control-allow-origin`, равный Origin; для production то же самое):
  ```bash
  curl -i -X OPTIONS https://easycontur.cloud-ip.cc/api/public/config \
    -H 'Origin: https://<ваш-space-домен>' \
    -H 'Access-Control-Request-Method: GET'
  curl -fsS https://easycontur.cloud-ip.cc/health
  ```
- **Проверка вебхуков**: в `/app/webhooks` создайте вебхук с публичным HTTPS URL и секретом (поле только на запись, после сохранения секрет не отображается). В журнале доставок должны появиться события `incident`/`antiraid`/`join_request`, состояния `delivered`/`pending`/`failed`, число попыток и HTTP-код; приватные адреса (`127.0.0.1`, `10.0.0.0/8`, `169.254.169.254`, `localhost`) должны отклоняться с `400`.

### Чек-лист для защиты/демо

1. `docker compose ps -a`: 9 долгоживущих сервисов работают, `migrate` завершён с кодом 0, `/ready` возвращает HTTP 200.
2. Открыть `https://easycontur.cloud-ip.cc` → лендинг, Playground (фишинг → `block`, безопасный текст → `allow`), демо-вход без регистрации.
3. `/app/grids`: создать сетку из 2+ чатов (Telegram/VK), применить режим/пороги/категории массово, выполнить gban — показать запись `ActionExecution` в журнале/аудите и блокировку нарушителя в чатах сетки.
4. `/app/webhooks`: создать вебхук (секрет только на запись), показать SSRF-отказ для `http://127.0.0.1/...`, журнал доставок и подпись `X-EasyContur-Signature` + `X-EasyContur-Timestamp`.
5. Витрина Space: открыть загруженный `web/dist-space`, проверить демо/Playground против API `https://easycontur.cloud-ip.cc` и отсутствие ошибок CORS в DevTools.
6. Проверить `/internal/events` снаружи → `404`; в логах `docker compose logs --tail=200 engine` нет токенов/секретов/паролей; `.env` не в git.
7. Зафиксировать, что архив сообщений не ведётся, ПДн маскируются до внешних вызовов, журналы доставок имеют TTL, а gban хранит только минимальные метаданные.
