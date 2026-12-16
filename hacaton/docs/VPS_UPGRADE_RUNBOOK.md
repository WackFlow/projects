# EasyContur: обновление действующего VPS

Дополнение к [DEPLOY.md, разделы 2–7](../DEPLOY.md) для Ubuntu и Docker Compose v2. Переход с `5ffb798` на принятый коммит `final-demo-polish`, Alembic `0008_onboarding` → `0015_integrations` → `0016_chat_ranks` (head). Это не разрешение на выпуск. Если фактическая база или цель другая, сначала пересмотрите разницу и план восстановления.

## Переменные

В отслеживаемом `hacaton/.env.example` было 39 уникальных имён, стало 60 (61 присваивание). **Добавлено 21, удалено 0**. Значения ранее существовавших переменных в шаблоне не изменились. Рабочее окружение не сравнивалось. Полный список добавлений:

| Назначение | Имена |
| --- | --- |
| Контекст | `CONTEXT_REDIS_URL`, `CONTEXT_CACHE_TTL_SECONDS` |
| Метрики и контроль зависших операций | `METRICS_TOKEN`, `WATCHDOG_INTERVAL_SECONDS`, `WEBHOOK_STALE_SECONDS`, `ACTION_STALE_SECONDS` |
| Архивы и демостенд | `BACKUP_ENCRYPTION_KEY`, `DEMO_SEED_PASSWORD` |
| Шифрование и сессии | `SECRET_KEY_RING`, `SESSION_COOKIE_SECURE`, `ENCRYPT_SENSITIVE_DATA` |
| Max и VK | `MAX_API_BASE_URL`, `MAX_WEBHOOK_SECRET`, `MAX_PROFILE`, `VK_GROUPS` |
| Повторная доставка вебхуков | `WEBHOOK_BREAKER_FAILURE_THRESHOLD`, `WEBHOOK_BREAKER_RECOVERY_SECONDS`, `WEBHOOK_JITTER_RATIO` |
| Связывание и массовые события | `QUICK_LINK_SECONDS`, `BLAST_CHAT_THRESHOLD`, `BLAST_WINDOW_SECONDS` |

`VK_GROUPS` указан дважды — оставьте одно определение. `MAX_BOT_TOKEN` перенесён, не добавлен. `MAX_API_BASE` остался в шаблоне; для нового поля движка проверяйте именно `MAX_API_BASE_URL`. Это разница шаблонов, не всех настроек `engine/app/config.py` и `bots/common/config.py`: например, `MAX_ENABLED` в список не входит.

Проверка из каталога приложения после получения и сверки `RELEASE` в разделе «Подготовка окна» (Bash, только имена). При отсутствии любого из коммитов остановитесь:

```bash
git cat-file -e '5ffb798:hacaton/.env.example'
git cat-file -e "${RELEASE:?}:hacaton/.env.example"
names() { git show "$1:hacaton/.env.example" | sed -nE 's/^([A-Za-z_][A-Za-z0-9_]*)=.*/\1/p' | LC_ALL=C sort -u; }
LC_ALL=C comm -13 <(names 5ffb798) <(names "${RELEASE:?}")
LC_ALL=C comm -23 <(names 5ffb798) <(names "${RELEASE:?}")
```

Сохраните прежнюю версию окружения в защищённом хранилище. Подготовьте новую там же, не заменяйте действующий файл шаблоном. Сохраните доступ к БД, ключи подписи и дешифрования, включая старые ключи кольца. Не совмещайте выпуск с ротацией. Для HTTPS нужны защищённые cookie; задайте отдельный токен метрик, иначе внутри сети доступ возможен без него. Демо не инициализируйте. Max подключайте отдельно по §7, только с секретом вебхука. Не выводите `.env`, развёрнутый `compose config`, заголовки сессии и сырые логи; не включайте `set -x`.

## Compose и Caddy

- PostgreSQL `16.16-alpine` и Redis `7.4.9-alpine` вместо плавающих тегов веток. Основной `redis` сохраняет AOF и том. Новый `redis_context` — отдельный кеш маскированного контекста без AOF, снимков и постоянного тома проекта. Не направляйте его в основной Redis.
- Раньше `engine` сам запускал Alembic. Теперь одноразовый `migrate` выполняет `python scripts/run_migrations.py` под advisory lock. `engine` ждёт успешного завершения и здоровых PostgreSQL и обоих Redis. Healthcheck сменился с `/health` на `/ready`; готовность не проверяет отдельный кеш контекста.
- Пересоберите и `caddy`: добавлены прокси `/live`, `/ready`, явный 404 для `/metrics` до SPA, сохранён 404 для `/internal/*`. CSP ограничивает скрипты собственным источником, соединения — разрешёнными адресами, запрещает встраивание; Permissions-Policy отключает в том числе камеру и геолокацию. Для другого домена заранее согласуйте CSP и CORS. Наружу только Caddy на 80/443.

## Подготовка окна

Назначьте ответственного, срок решения об откате и допустимую потерю данных. Заранее отрепетируйте восстановление, проверьте свободные диск и память, доступ к консоли, отсутствие параллельных деплоев, поллеров и обновлений Docker. Сверьте проект `easycontur`, существующие тома и версии: не допускайте понижения PostgreSQL/Redis. Подготовьте закрытый зашифрованный каталог `/var/backups/easycontur` вне Git с доступом только оператора. Нужны Bash, `curl`, `jq`, Compose с `--wait`.

Блоки выполняйте последовательно в отдельном Bash на VPS. При ошибке остановитесь, не открывайте трафик. В новой сессии восстановите переменные из журнала окна. `RELEASE` ниже применим только после одобрения и публикации именно этого SHA в `origin/main`.

```bash
set -euo pipefail
umask 077
cd /opt/easycontur/hacaton
read -rp 'Approved release SHA (40 hex): ' RELEASE
[[ "$RELEASE" =~ ^[0-9a-f]{40}$ ]]
OLD=$(git rev-parse HEAD)
test "$OLD" = 5ffb798614877f81c205fb5e0bf58b256a89548f
test "$(git branch --show-current)" = main
test -z "$(git status --porcelain)"
git fetch origin main
test "$(git rev-parse FETCH_HEAD)" = "$RELEASE"
git merge-base --is-ancestor "$OLD" "$RELEASE"
docker compose config -q
docker compose ps -a
running_image() { docker inspect --format '{{.Image}}' "$(docker compose ps -q "$1")"; }
docker image tag "$(running_image engine)" "easycontur-backend:rollback-$OLD"
docker image tag "$(running_image caddy)" "easycontur-caddy:rollback-$OLD"
docker pull postgres:16.16-alpine
docker pull redis:7.4.9-alpine
```

Запишите оба SHA, ID образов и имена томов. Убедитесь, что все адаптеры используют тот же образ, что `engine`. Локальные `latest` перезаписываются сборкой; защитите резервные теги от очистки. SHA фиксирует код, но не гарантирует неизменность образов реестра — сверяйте их digest с одобренными.

## Копия и восстановление

Закройте вход на внешнем шлюзе или сетевом периметре, оставив доступ оператору по HTTPS и SSH. Дождитесь окончания запросов, приостановите внешнюю доставку и фоновые задания, исключите автоматический перезапуск. Остановите писателей, **оставив PostgreSQL работающим**. Проверьте отсутствие сторонних записей до конца копирования.

```bash
docker compose stop caddy telegram_moderator telegram_config telegram_support vk_adapter engine
DIR=$(mktemp -d /var/backups/easycontur/window.XXXXXXXX)
DUMP="$DIR/before.dump"
docker compose exec -T postgres sh -ec 'exec pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB"' > "$DUMP"
test -s "$DUMP"
sha256sum "$DUMP" > "$DIR/SHA256SUMS"
sha256sum -c "$DIR/SHA256SUMS"
```

Проверьте реальное восстановление, а не только оглавление. Ниже временный PostgreSQL без сети, портов и производственных томов. Требуется достаточно памяти для БД в tmpfs; иначе используйте отдельный изолированный хост по §6. Доверенная локальная аутентификация допустима только в этом одноразовом контейнере.

```bash
(
  DRILL=$(docker run -d --rm --network none --tmpfs /var/lib/postgresql/data \
    -e POSTGRES_HOST_AUTH_METHOD=trust postgres:16.16-alpine)
  trap 'docker stop "$DRILL" >/dev/null' EXIT
  for i in {1..60}; do
    docker exec "$DRILL" pg_isready -h 127.0.0.1 -U postgres >/dev/null && break
    sleep 1
  done
  docker exec "$DRILL" pg_isready -h 127.0.0.1 -U postgres
  docker exec "$DRILL" createdb -U postgres easycontur_restore_drill
  docker exec -i "$DRILL" pg_restore --exit-on-error --no-owner --no-acl \
    -U postgres -d easycontur_restore_drill < "$DUMP"
  test "$(docker exec "$DRILL" psql -XAt -v ON_ERROR_STOP=1 -U postgres \
    -d easycontur_restore_drill -c 'SELECT version_num FROM alembic_version')" = 0008_onboarding
)
```

Сохраните путь, сумму и результат проверки, обеспечьте защищённую внешнюю копию. `pg_dump` сам не шифрует архив и не сохраняет глобальные роли; проверка не подтверждает права, наличие ключей и целостность бизнес-данных. Проверьте их отдельно. При любой ошибке **не переходите к миграциям**. До смены версии и окружения можно вернуть остановленные сервисы через `docker compose start engine caddy telegram_moderator telegram_config telegram_support vk_adapter` и проверить старую версию.

## Обновление

Только после проверки копии установите подготовленное окружение штатным защищённым способом в `/opt/easycontur/hacaton/.env` с правами `0600`. Блок ниже разделяет запуск из §7: сначала инфраструктура, миграция и приложение, затем поллеры. Ограничение входа сохраняйте; учтите, что сам движок может начать фоновые записи и доставку.

Пересоберите весь стек приложения, включая всех четырёх ботов. В этой версии `migrate` и боты используют общий образ `easycontur-backend:latest`, собираемый через `engine`. Compose может пропустить сервисы без собственного `build:`. Поэтому ниже обязательны пересоздание контейнеров и сравнение ID образов, а не только перезапуск.

```bash
git merge --ff-only "$RELEASE"
test "$(git rev-parse HEAD)" = "$RELEASE"
docker compose config -q
docker compose build engine caddy telegram_moderator telegram_config telegram_support vk_adapter
docker compose up -d --no-build --pull never --wait --wait-timeout 240 engine caddy
docker compose ps -a
test "$(docker inspect -f '{{.State.Status}}:{{.State.ExitCode}}' "$(docker compose ps -aq migrate)")" = exited:0
docker compose exec -T engine alembic current | grep -F '0016_chat_ranks (head)'
docker compose exec -T engine python -c 'import asyncio; from app.cache.base import get_context_cache, RedisCache; c=get_context_cache(); assert isinstance(c, RedisCache) and asyncio.run(c.health())'
```

Требуется `0016_chat_ranks (head)`. При тайм-ауте сначала выясните, завершился ли `migrate`; не прерывайте работающую миграцию и не запускайте вторую. При ошибке оставьте вход закрытым и переходите к решению об откате.

## Проверки

С разрешённого адреса через публичный HTTPS-домен Caddy, без токенов, перенаправлений и отключения TLS-проверок (при необходимости замените публичный адрес):

```bash
set -euo pipefail
BASE=https://easycontur.cloud-ip.cc
status() { curl -sS --max-time 10 -o /dev/null -w '%{http_code}' "$BASE$1"; }
test "$(status /health)" = 200
curl -fsS --max-time 10 "$BASE/health" | jq -e '.status == "ok" and .database == "ok"' >/dev/null
test "$(status /ready)" = 200
curl -fsS --max-time 10 "$BASE/ready" | jq -e '.ready == true and .checks.redis.mode == "redis" and .checks.migrations.current == "0016_chat_ranks"' >/dev/null
test "$(status /internal/metrics)" = 404
test "$(status /metrics)" = 404
```

В чистом браузере откройте SPA, обновите вложенную страницу, войдите тестовой учётной записью. В DevTools проверьте наличие CSP и Permissions-Policy у документа, загрузку ресурсов и отсутствие блокировок CSP для штатных запросов. В тестовой организации сохраните обратимую настройку и верните её обратно. У штатного изменяющего запроса с cookie должен присутствовать `X-CSRF-Token` без ошибок CSRF; завершите сеанс. Не копируйте значения, HAR или снимки заголовков. Не отключайте защиты.

При успехе разрешите обработку очередей и запустите единственный комплект адаптеров на VPS:

```bash
docker compose up -d --no-deps --force-recreate --no-build --pull never --wait --wait-timeout 240 telegram_moderator telegram_config telegram_support vk_adapter
for bot in telegram_moderator telegram_config telegram_support vk_adapter; do
  test "$(running_image "$bot")" = "$(running_image engine)"
done
docker compose ps -a
```

Ожидаются девять работающих сервисов и завершённый `migrate` с кодом 0. Откройте трафик, возобновите доставку, повторите HTTP-проверки извне. Следите за ошибками, задержкой и очередями до конца окна; при регрессии снова закройте вход.

## Откат

**Быстрый путь только при подтверждённой совместимости** схемы, формата данных, ключей и очередей с прежним кодом. Для `5ffb798` требуется неповреждённая `0008_onboarding` без частичных изменений: старый образ сам вызывает `alembic upgrade head` и не знает `0016_chat_ranks`. Совпадения строки версии недостаточно. После успешной миграции на `0016` прямой откат на `0008` запрещён.

1. Закройте вход и остановите писателей командой из раздела «Копия и восстановление». Убедитесь, что миграция не выполняется и PostgreSQL доступен. При неизвестном состоянии остановитесь и привлеките ответственного за БД.
2. При несовместимости сохраните текущее состояние отдельно. Согласуйте потерю или перенос записей после копии. Восстановите проверенный дамп **в новый изолированный кластер** по §6 с восстановлением ролей, прав и ключей. Проверьте данные и очереди. Отдельно согласуйте переключение: Compose задаёт адрес PostgreSQL для движка, простой замены `DATABASE_URL` в файле недостаточно. Следующий блок не переключает БД.
3. Только для совместимой БД в текущем проекте верните прежнее окружение из хранилища. В том же каталоге с сохранённым `OLD` выполните:

```bash
set -euo pipefail
cd /opt/easycontur/hacaton
test "${OLD:?}" = 5ffb798614877f81c205fb5e0bf58b256a89548f
test -z "$(git status --porcelain)"
test "$(docker compose exec -T postgres sh -ec 'psql -XAt -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT version_num FROM alembic_version"')" = 0008_onboarding
git switch --detach "$OLD"
docker compose config -q
docker image tag "easycontur-backend:rollback-$OLD" easycontur-backend:latest
docker image tag "easycontur-caddy:rollback-$OLD" easycontur-caddy:latest
docker compose up -d --no-deps --no-build --pull never --force-recreate --wait --wait-timeout 240 engine caddy
```

Проверьте старые `/health`, вход и `/internal/metrics` (404). Старый Caddy не проксирует `/ready` и не закрывает `/metrics` отдельным правилом: ответ SPA не означает готовность. До открытия входа обеспечьте внешний 404 для `/metrics`, проверьте его и только затем запустите адаптеры командой из раздела «Проверки». Зафиксируйте состояние detached HEAD; возврат на `main` — отдельный согласованный выпуск.

Не меняйте имя проекта, не удаляйте `postgres_data`, `redis_data`, `caddy_data`, `caddy_config`. Не используйте `down -v`, очистку томов, `downgrade base`, восстановление поверх рабочей БД или автоматический откат образов хранилищ. При сомнениях оставьте систему в обслуживании.
