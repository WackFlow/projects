# Деплой EasyContur на VPS (Ubuntu 24.04, Docker Compose + Caddy HTTPS)

Схема: наружу открыты только `80/443` у `caddy`. `engine`, `postgres`, `redis` и боты работают во внутренних сетях Docker без опубликованных портов; `caddy` раздаёт статику из `/srv` (вшита в образ, без named volume) и проксирует только `/api/*` и `/health` на `engine:8000`. `/internal/*` снаружи всегда `404`. TLS-сертификат Caddy получает автоматически (Let's Encrypt) для `DOMAIN`.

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

Скопируйте репозиторий (или архив проекта) на сервер, например в `/opt/easycontur`, и создайте `.env` рядом с `docker-compose.yml`:

```bash
cd /opt/easycontur
cp .env.example .env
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
- `BRAND_NAME=EasyContur`
- `TELEGRAM_MODERATOR_BOT_TOKEN=...`, `TELEGRAM_CONFIG_BOT_TOKEN=...`, `TELEGRAM_SUPPORT_BOT_TOKEN=...`
- `TELEGRAM_MODERATOR_BOT_USERNAME=EasyConturMod_bot`, `TELEGRAM_CONFIG_BOT_USERNAME=EasyContur_app`, `TELEGRAM_SUPPORT_BOT_USERNAME=EasyConturHelp_bot`
- `SUPERADMIN_TELEGRAM_IDS=...` (Telegram ID владельца/суперадмина, через запятую)

Пример генерации секретов (не коммитьте вывод и `.env` в git):

```bash
python3 - <<'PY'
import base64, secrets
print("POSTGRES_PASSWORD=" + secrets.token_hex(24))
print("INTERNAL_SERVICE_TOKEN=" + secrets.token_urlsafe(40))
print("JWT_SECRET=" + secrets.token_hex(32))
print("SECRET_KEY=" + base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())
PY
```

`.env` должен оставаться только на сервере с правами `600` и не попадать в образы (исключён `.dockerignore`) и в git.

## 3. Запуск стека

```bash
cd /opt/easycontur
docker compose config -q
docker compose up -d --build
docker compose ps
```

Сервисы: `postgres` (healthcheck), `redis` (healthcheck), `engine` (при старте `alembic -c alembic.ini upgrade head`, затем `uvicorn ... --proxy-headers --forwarded-allow-ips="*"`, healthcheck `/health`), `telegram_moderator` и `telegram_config` (long polling, ждут healthy `engine`), `caddy` (`80/443`, TLS и статика). Порт `8000` у `engine` наружу не опубликован.

## 4. Логи и проверка

```bash
docker compose ps
docker compose logs -f --tail=100 engine caddy
docker compose logs --tail=100 telegram_moderator telegram_config postgres redis
```

Проверка HTTPS и закрытого internal API снаружи:

```bash
curl -fsS https://easycontur.cloud-ip.cc/health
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
docker compose exec -T redis redis-cli --scan --pattern '*'
```

Ожидается `RedisCache True` и ненулевой `DBSIZE` (ключи rate-limit/кеша). Для персистентности Redis включён AOF (`--appendonly yes`) и volume `redis_data`.

## 6. Бэкап PostgreSQL

Разовая резервная копия (файл создаётся на сервере, вне репозитория):

```bash
mkdir -p /var/backups/easycontur
docker compose exec -T postgres pg_dump -U "${POSTGRES_USER:-postgres}" -d "${POSTGRES_DB:-chat_shield}" \
  | gzip > "/var/backups/easycontur/chat_shield_$(date +%Y%m%d_%H%M%S).sql.gz"
```

Восстановление (пример):

```bash
gunzip -c /var/backups/easycontur/chat_shield_YYYYMMDD_HHMMSS.sql.gz \
  | docker compose exec -T postgres psql -U "${POSTGRES_USER:-postgres}" -d "${POSTGRES_DB:-chat_shield}"
```

Добавьте ежедневный бэкап в cron (пример — 03:30, хранение 14 дней):

```cron
30 3 * * * cd /opt/easycontur && docker compose exec -T postgres pg_dump -U postgres -d chat_shield | gzip > /var/backups/easycontur/chat_shield_$(date +\%Y\%m\%d_\%H\%M\%S).sql.gz && find /var/backups/easycontur -name '*.sql.gz' -mtime +14 -delete
```

Проверьте восстановление на отдельной тестовой БД перед реальным использованием.

## 7. Обновление и обслуживание

```bash
cd /opt/easycontur
git pull --ff-only
docker compose up -d --build
docker compose ps
```

При ребилде `caddy` получает свежий фронт из нового образа (`/srv` не в named volume). Данные PostgreSQL/Redis и сертификаты Caddy лежат в именованных томах и сохраняются. Для остановки: `docker compose down` (без `-v`, если нужно сохранить тома).
