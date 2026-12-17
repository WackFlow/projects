# EasyContur: руководство по API (этап 8)

Для оценки текста используйте `POST /api/v1/check`. Если сообщение должно пройти обработку как событие чата, используйте `POST /api/v1/ingest`. Для уведомлений в обратном направлении настройте исходящий вебхук: тогда **EasyContur отправляет POST на ваш URL**, а ваш сервер проверяет подпись.

## Панель Wave 2

Префикс `/api/panel`, сессия браузера и CSRF для изменений. Ключ `/api/v1` не заменяет вход в панель. До `GET /me` с `onboarding_complete: true` завершите подтверждение почты (если указана) и Telegram. Вход через Telegram уже подтверждает Telegram. Одобрение организации проверяется отдельно.

- `POST /auth/magic` принимает `token` из ссылки Конфигуратора. Срок действия 5 минут, повторный обмен возвращает 401. После входа открывается профиль в `/app/settings` с обычными проверками регистрации. Ссылку и код выдают только в личный чат инициатора. ID настроенных ботов платформы не допускаются к входу и привязке.
- `POST /auth/email/verify/request` отправляет код на адрес текущей учётной записи. `POST /auth/email/verify` принимает `code` строкой, включая начальные нули.
- `POST /auth/password/reset/request` принимает `email`; ответ не подтверждает существование учётной записи. `POST /auth/password/reset` принимает `email`, `code`, `new_password`. Код восстановления не подходит для подтверждения адреса. При 429 подождите, при 503 проверьте SMTP. Не записывайте тела запросов в журнал.
- Владелец назначает ранг в Telegram-чате и отдельно разрешает или отзывает веб-доступ: `PUT /chats/{id}/staff/{user_id}/panel-access`, `enabled` (логическое значение). Для рангов 1 и 2 открыты назначенные чаты, инциденты, трассы и апелляции. Ранги 3 и 4 также меняют правила и управляют младшими рангами. Ранг 5 даёт полномочия на уровне всей организации, включая ключи. Выдавайте его только доверенным лицам.
- `GET /me`: `chats_count` показывает число доступных чатов. Для подтверждённого владельца одобренной активной организации `recent_chats` содержит до пяти последних чатов по убыванию `id` (`id`, `title`, `platform`), иначе это пустой список. Полный список доступен через `GET /chats` с пагинацией.
- Внутренний `POST /internal/migrate-chat` принимает `external_chat_id` и `migrate_to_chat_id` из сервисного сообщения Telegram. При повторе или отсутствии привязки возвращает `migrated: false`, при занятом целевом ID возвращает 409. Новые чаты не создаёт.
- Конфигуратор: `POST /internal/config/organizations/select` принимает `telegram_id` и `org_id`, сохраняет выбор и возвращает карточку. Владелец одобренной недемонстрационной организации получает `can_rename: true`, `chats_count` и до пяти `recent_chats`. `POST /internal/config/organizations/rename` принимает те же поля и `name` (одна строка, 1–100 символов после обрезки пробелов). Проверяет активную организацию, владельца и членство, возвращает обновлённую карточку. При устаревшем выборе возвращает 403, не переключая организацию.
- `GET /byok` возвращает настройки активной организации с маской вместо ключа. Владелец передаёт `protocol` (`openai` или `anthropic`), HTTPS `base_url` и `api_key` в `POST /byok/models` для получения списка моделей. `PUT /byok` принимает те же поля, `text_model`, необязательные `vision_model`, `stt_model` (только OpenAI) и `enabled` (по умолчанию выключено). Опустить ключ можно только при неизменных протоколе и адресе. Не передавайте маску вместо ключа. `POST /byok/test` проверяет доступ к провайдеру, но не гарантирует доступность каждой модели. `DELETE /byok` удаляет настройки организации.

## Панель Wave 3

Контракт рабочего дерева, не признак доступности на сервере. Префикс `/api/panel`, авторизация и CSRF как выше. Для модераторов рангов 3–4 нужны права на конкретный чат. Ранги 1–2 не меняют политику.

`GET /chats/{chat_id}` возвращает расширенные правила в `settings.advanced` при наличии доступа к настройкам. `PATCH /chats/{chat_id}` объединяет объект с текущими значениями; список `delete_types` заменяется целиком. Например, включить эскалацию после трёх предупреждений и отключить удаление по типу сообщения:

```json
{"settings":{"advanced":{"warn_threshold":3,"warn_action":"mute","warn_minutes":30,"delete_types":[]}}}
```

| Поля `advanced` | Значения и поведение |
| --- | --- |
| `warn_threshold`, `warn_action`, `warn_minutes` | 0–100 (0 выключает эскалацию). При достижении ровно этого числа активных предупреждений командой `/warn` — `mute` (по умолчанию) или `ban`. Для мута 1–525600 минут, по умолчанию 60. Не заменяет матрицу автоматических санкций. |
| `night_enabled`, `night_start`, `night_end`, `utc_offset` | Часы 0–23, по умолчанию с 23 до 7, конец не включён. При включении часы должны различаться. Целое смещение от UTC −12…+14, по умолчанию 0, без перехода на летнее время. |
| `captcha_enabled`, `sandbox_minutes`, `join_check_enabled` | Кнопочная капча, ограничение новичка текстом на 0–10080 минут (0 выключает), проверка заявок: низкий риск — одобрить, средний — оставить на рассмотрение, высокий — отклонить. |
| `vision_enabled`, `stt_enabled`, `stickers_enabled` | Независимые флаги. Для фото и наборов стикеров нужен `vision_model`, для голосовых и кружков — `stt_model`. Все флаги `*_enabled` из этой таблицы по умолчанию `false`. |
| `trust_threshold`, `sticker_ttl_days` | Порог 0–100 (50): новое обращение к медиа-ИИ только при оценке **ниже** порога. Вердикт набора кешируется в чате на 1–365 дней (7). Доверие не отключает поиск по хешу или уже известную блокировку набора. |
| `delete_types` | По умолчанию `[]`. Без повторов: `photo`, `video`, `voice`, `video_note`, `audio`, `document`, `sticker`, `animation`, `link`, `forward`, `contact`, `location`, `poll`, `channel`, `inline_bot`, `command`, `custom_emoji`, `game`, `join`, `leave`. `join` и `leave` относятся к служебным сообщениям, не к исключению участников. |

`POST /chats/{chat_id}/copy-to-org` без тела — только владелец организации, не ранг 5. Источник — активный чат с настройками. Ответ `{"copied":2}` означает две обновлённые политики. Все остальные активные чаты организации получают режим, пороги, категории, тексты правил и приветствия, стоп-слова, матрицу санкций, фильтры, правила вступления и `advanced`. Версия каждого получателя меняется. Права, белый список, ключи, доставка, временные ограничения и теневой режим остаются локальными. Это разовая перезапись, не синхронизация. Откат к версии до `0020_advanced` вернёт расширенные правила к значениям по умолчанию.

`PUT /integrations`: владелец или ранг 5 передаёт `virustotal_api_key` (64 шестнадцатеричных символа). Пропуск поля сохраняет ключ, пустая строка удаляет его. `GET /integrations` показывает `virustotal.key_configured`, не ключ и не наличие серверного резерва. Это не настройка `/byok`.

### Внутренний контракт Telegram

Пути `/internal/*` предназначены только для доверенного адаптера. Не публикуйте их. `POST /internal/protection/report` ограничен двумя жалобами в минуту от участника и десятью на чат. `/internal/protection/decision` повторно проверяет чат и права для `dismiss`, `del`, `mute`; `/internal/protection/night` обслуживает смену режима. Кнопки жалобы не являются постоянной очередью заявок.

**Контракт адаптера, не гарантия сквозной обработки.** Для обработки нужны и маршрут планирования в движке, и вызов проверки медиа в обработчике события. Адаптер запрашивает `POST /internal/media-plan` с событием без файла. Только для подходящего `plan` он готовит верхнеуровневое `media: {kind, data}` для `POST /internal/events`. Нет плана, ошибка или несовпадение типа — без скачивания. `/api/v1/check` и `/api/v1/ingest` не являются API загрузки файлов.

- `hash`: SHA-256 документа до 10 МиБ, 64 символа lowercase hex. Внешним сервисам поиска передаётся хеш, не файл.
- `vision` / `stickers`: JPEG до 512 КиБ в base64. Фото или миниатюра анимации; для набора — отправленный стикер и до 15 дополнительных образцов. `stt`: OGG или MP4 в base64, до 2 МиБ и 60 секунд. Включённый BYOK-провайдер получает содержимое. OCR или расшифровка (до 4096 символов) может стать частью текста события; не считайте её исключённой из хранения инцидента.
- Оценка доверия учитывает время с первого появления в чате и чистые сообщения. Без истории, при активной санкции или ненулевых счётчиках предупреждений/страйков оценка 0. Привилегированным авторам новый медиа-ИИ не назначается. Лимиты медиа — 5 на пользователя и 60 на организацию в минуту. Ошибка или пропуск не означают отрицательного вердикта.
- Текстовый L2 обрабатывает сообщение как данные, ограничивает его 8192 символами и требует структурированный ответ. На организацию и автора — 6 попыток в минуту и 100 в сутки суммарно для обеих ступеней, без попаданий в кеш. Неизвестные авторы делят лимит. Это не квота Vision, STT или VirusTotal.

## Первые запросы

В примерах Bash `BASE` — адрес движка без завершающего `/`, `API_KEY` — ключ организации, доступный только серверу интеграции. Не передавайте ключ в URL или браузер. Для удалённых подключений используйте HTTPS.

```bash
BASE=http://127.0.0.1:8000
curl -sS -i "$BASE/ready"
curl -sS "$BASE/api/v1/capabilities"

# Анонимная проверка, без LLM
curl -sS -i "$BASE/api/v1/check" -H 'Content-Type: application/json' \
  --data-binary '{"text":"Когда начнётся встреча?"}'

# Проверка с политикой собственного чата
curl -sS -i "$BASE/api/v1/check" -H "X-API-Key: ${API_KEY:?}" \
  -H 'Content-Type: application/json' \
  --data-binary '{"text":"Встреча в 15:00","platform":"telegram","chat_id":"-10042","use_llm":false}'

# Событие: может создать инцидент и вернуть действия модерации
curl -sS -i "$BASE/api/v1/ingest" -H "X-API-Key: ${API_KEY:?}" \
  -H 'Content-Type: application/json' \
  --data-binary '{"type":"message","platform":"telegram","update_id":501,"chat":{"external_id":"-10042"},"user":{"id":"7"},"message":{"id":"81","text":"Встреча в 15:00"}}'
```

* **`check`**: `text` обязателен (0–8000 символов), `urls` — до 20 строк, `stop_words` — до 100, `rules_text` — до 4000 символов. Пороги `review_threshold` и `block_threshold` — 0–100 (по умолчанию 40 и 70), `deadline_ms` — 1–120000, `dedup_id` — до 180 символов. Политика чата применяется только при совпадении `platform`, внешнего `chat_id` и организации ключа. Иначе проверка идёт без настроек этого чата. В ответе смотрите `verdict`, `action`, `score`, `categories`, `explanation`, `findings`, `requires_manual_review`, `llm_used` и `latency_ms`.
* **`ingest`**: обязательны `type` и `chat.external_id`. Типы: `message`, `edit`, `delete`, `join`, `leave`, `chat_member`, `chat_join_request`, `callback`, `command`. Передавайте идентификаторы чата, пользователя и сообщения строками. В ответе есть `actions` (может быть пустым), `incident_id` (может быть `null`), `verdict`, `score`, `dry_run`. HTTP 200 означает обработку запроса, а не разрешение сообщения или подтверждение исполнения действий.
* **Диагностика**: `GET /live` проверяет процесс, `GET /ready` — готовность (200/503). У `GET /health` проверяйте тело: возможен `status: degraded` при HTTP 200. `GET /metrics` отдаёт текст Prometheus; если задан `METRICS_TOKEN`, нужен `X-Metrics-Token` или `Authorization: Bearer …` с токеном метрик.

## Доступ и лимиты

`X-API-Key` нужен для `ingest` (право `ingest`) и необязателен для `check` (право `check`). Право `*` покрывает оба метода. Нужна одобренная организация, не демо. Неверный непустой ключ не переключает запрос в анонимный режим. Без ключа `check` принудительно отключает LLM, даже при `use_llm: true`.

Управление ключами и вебхуками — через **сессию панели**, не через `X-API-Key`. Для защищённых методов `/api/panel` используйте `Authorization: Bearer <токен сессии>` либо cookie `ec_session`. При изменениях через cookie нужны разрешённый `Origin` или `Referer` и `X-CSRF-Token` со значением cookie `ec_csrf`. Для Bearer источник проверяется, если указан. `/internal/*` предназначены для сервисов с `X-Internal-Token`, не для клиентских интеграций.

Редактор может создать ключ через `POST /api/panel/api-keys`, например с телом `{"name":"Проверка","scopes":["check"],"per_minute_limit":120}`. Без `scopes` выдаются оба права. Сохраните `api_key` из ответа создания или ротации (`POST /api/panel/api-keys/{key_id}/rotate`); список `GET /api/panel/api-keys` показывает префикс, не полный ключ. Отзыв — `DELETE /api/panel/api-keys/{key_id}`.

Лимиты по умолчанию, окна по календарным минутам и суткам UTC:

| Запросы | Счётчик | Настройка | `Retry-After` при 429 |
|---|---|---|---|
| Анонимный `check` | 60/мин на `request.client.host` | `RATE_LIMIT_ANONYMOUS_PER_MINUTE` | не задан |
| Анонимный `check` | 200/сутки на IP клиента | `ANONYMOUS_CHECK_PER_IP_DAILY_LIMIT` | 3600 с |
| Анонимный `check` | 5000/сутки суммарно | `ANONYMOUS_CHECK_GLOBAL_DAILY_LIMIT` | 3600 с |
| `check` и `ingest` вместе | 600/мин на ключ | `RATE_LIMIT_API_KEY_PER_MINUTE`; приоритет у `per_minute_limit` ключа (1–100000) | 60 с |

Дневные ограничения действуют при положительных значениях. `Retry-After: 3600` не означает сброс суточной квоты через час. Если заголовка нет, дождитесь следующей минуты и добавьте небольшую случайную задержку.

## Ошибки

Для `HTTPException` читайте JSON-поле `detail`, например `{"detail":"Нужен заголовок X-API-Key"}`. При ошибке валидации FastAPI `detail` обычно массив: `loc` указывает путь к полю, `msg` и `type` — причину. Не рассчитывайте на этот формат для `/ready` и ошибок прокси.

| HTTP | Что проверить |
|---|---|
| 400 | Неподдерживаемое право ключа, событие или отклонённый URL вебхука. Исправьте параметры. |
| 401 | Нет обязательного ключа, ключ неверен, отозван или просрочен; в панели — недействительная сессия. |
| 403 | Права ключа, статус организации, роль редактора или CSRF и источник запроса панели. |
| 404 | Проверьте путь, ID и доступность ресурса в своей организации. |
| 409 | Для `ingest` чат принадлежит другой организации. Проверьте ключ и внешний ID. |
| 422 | Сверьте типы, обязательные поля и ограничения длины. Например, `{}` для `check` не содержит `text`. |
| 429 | Превышена квота. Учитывайте `Retry-After` и окно счётчика. |
| 5xx | Проверьте готовность сервиса. После тайм-аута или сбоя не повторяйте `ingest` вслепую: событие могло сохраниться. |

## Исходящие вебхуки и ротация

`POST /api/panel/webhooks` принимает `url`, `secret` (8–200 символов), необязательный `secret_secondary` той же длины и `events` (по умолчанию `["incident"]`; также `antiraid`, `join_request` или `all`). Выберите публичный HTTPS-адрес, разрешённый настройками сервера. `GET /api/panel/webhooks` возвращает `items` и `allowed_events`.

При `PATCH /api/panel/webhooks/{webhook_id}` с новым `secret` прежний основной секрет становится вторичным. Явный `secret_secondary` переопределяет этот выбор. Сначала подготовьте получатель к обоим ключам. После перехода оставьте у получателя только новый ключ. `null` не очищает вторичный секрет на стороне отправителя, а пустая строка не проходит ограничение длины модели.

Движок отправляет `Content-Type: application/json`. Тело `generic` содержит `schema_version`, `event`, `data`; `slack` добавляет `text`, `discord` — `content`.

| Заголовок | Содержание |
|---|---|
| `X-EasyContur-Timestamp` | Unix-время попытки в целых секундах, не миллисекундах |
| `X-EasyContur-Signature` | `sha256=` и 64 строчные hex-цифры HMAC основным секретом |
| `X-EasyContur-Signature-Secondary` | Такой же формат, но вторичный секрет; отсутствует без него |
| `X-EasyContur-Event`, `X-EasyContur-Schema-Version` | Тип события и версия схемы (`1.0`) |
| `X-EasyContur-Delivery` | ID доставки |
| `X-EasyContur-Idempotency`, `Idempotency-Key` | Один и тот же ключ идемпотентности доставки |

### Что именно проверять

1. Получите исходные **байты тела** до разбора JSON. Отправитель использует `json.dumps(body, ensure_ascii=False).encode("utf-8")`. Не меняйте пробелы, порядок полей, Unicode или конечный перевод строки. Подписывается всё тело, не только `data`.
2. Отклоните отсутствующий или некорректный timestamp и `abs(now_seconds - timestamp) > 300` (включая слишком далёкое будущее). Синхронизируйте часы. Для HMAC сохраните исходную строку timestamp.
3. Для каждого доверенного непустого секрета вычислите `HMAC-SHA256(UTF8(secret), ASCII(timestamp) || 0x2e || raw_body)`. Точка — ровно один байт. Подписи независимы, не вложены. При ротации достаточно **одного** совпадения с любой из двух подписей. Сравнивайте за постоянное время. Примеры требуют префикс `sha256=` как на проводе; вспомогательная функция движка допускает также голый hex.
4. Окно времени не исключает повтор внутри окна. После проверки HMAC атомарно зарегистрируйте отпечаток подписанных байтов `SHA256(timestamp + "." + raw_body)` в общем хранилище для этого вебхука до `timestamp + 301` секунд Unix. Отдельно обеспечьте уникальность `(вебхук, Idempotency-Key)` для повторных попыток с новым timestamp. Метаданные доставки **не подписаны**: не используйте их вместо проверки HMAC; тип события берите из проверенного тела. Одинаковые тела в одну секунду неразличимы по подписи — учитывайте это при выборе бизнес-ключа.
5. Сохраняйте событие и отметки о приёме в одной транзакции. Для уже сохранённого повтора верните 2xx без повторной обработки. При неверной подписи или просрочке не выполняйте действие. При сбое сохранения не помечайте событие принятым.

Успех — любой 2xx. Тайм-аут HTTP-клиента — 5 с, перенаправления не выполняются, по умолчанию до трёх попыток. Диагностика: `GET /api/panel/webhooks/{webhook_id}/deliveries`; повторная постановка — `POST /api/panel/webhooks/deliveries/{delivery_id}/requeue`.

### Python 3

`headers` — регистронезависимое отображение HTTP-заголовков, `raw` — `bytes` (в FastAPI: `await request.body()`). Функции ниже проверяют подпись и время; перед выполнением действия примените шаги 4–5.

```python
import hmac
import re
import time

def verify(headers, raw, secrets, now=None):
    ts = headers.get("X-EasyContur-Timestamp", "")
    if not re.fullmatch(r"[0-9]{1,12}", ts):
        return False
    if abs((int(time.time()) if now is None else now) - int(ts)) > 300:
        return False
    msg = ts.encode("ascii") + b"." + raw
    names = ("X-EasyContur-Signature", "X-EasyContur-Signature-Secondary")
    valid = False
    for key in secrets:
        if not key:
            continue
        expected = "sha256=" + hmac.digest(key.encode("utf-8"), msg, "sha256").hex()
        for name in names:
            value = headers.get(name, "")
            if re.fullmatch(r"sha256=[0-9a-f]{64}", value):
                valid |= hmac.compare_digest(expected, value)
    return valid
```

### JavaScript (Node.js, CommonJS)

Передайте `req.headers` (имена в нижнем регистре), исходный `Buffer` и массив доверенных секретов. Не используйте `JSON.stringify(req.body)`.

```js
const { createHmac, timingSafeEqual } = require('node:crypto');

function verify(headers, raw, secrets, now = Math.floor(Date.now() / 1000)) {
  const ts = headers['x-easycontur-timestamp'];
  if (typeof ts !== 'string' || !/^[0-9]{1,12}$/.test(ts) ||
      Math.abs(now - Number(ts)) > 300 || !Buffer.isBuffer(raw)) return false;
  const signatures = [headers['x-easycontur-signature'],
                      headers['x-easycontur-signature-secondary']];
  let valid = false;
  for (const key of secrets) {
    if (!key) continue;
    const expected = createHmac('sha256', Buffer.from(key, 'utf8'))
      .update(ts + '.', 'ascii').update(raw).digest();
    for (const value of signatures) {
      if (typeof value !== 'string' || !/^sha256=[0-9a-f]{64}$/.test(value)) continue;
      if (timingSafeEqual(expected, Buffer.from(value.slice(7), 'hex'))) valid = true;
    }
  }
  return valid;
}
```

### Bash и curl: локальный контрольный пример

`curl` сам не проверяет HMAC. Здесь Bash передаёт тело без перевода строки через stdin, Python 3 проверяет обе подписи с `compare_digest`. Секреты и часы синтетические. В рабочем обработчике используйте серверное время, а не время из запроса как `now`. Для реального тела читайте поток байтов напрямую: подстановка `$(...)` удаляет конечные переводы строк.

```bash
body='{"schema_version": "1.0", "event": "incident", "data": {"incident_id": 42}}'
ts=1700000000
primary=sha256=3fc7faef6ac3732d729ad85c7ea6b0fbb1a7dde23678cacd66cfa36af9ecab9b
secondary=sha256=781f15e5ea1aed23316a440928e011a1173114d6ca3cf247810a4fa00b7b9ee8

printf '%s' "$body" | python3 -c '
import hmac, re, sys
ts, *values = sys.argv[1:]
now = 1700000000  # только для теста
if not re.fullmatch(r"[0-9]{1,12}", ts) or abs(now - int(ts)) > 300:
    sys.exit(1)
msg = ts.encode("ascii") + b"." + sys.stdin.buffer.read()
ok = False
for key in (b"demo-new", b"demo-old"):
    expected = "sha256=" + hmac.digest(key, msg, "sha256").hex()
    for value in values:
        if re.fullmatch(r"sha256=[0-9a-f]{64}", value):
            ok |= hmac.compare_digest(expected, value)
sys.exit(0 if ok else 1)
' "$ts" "$primary" "$secondary" && printf 'OK\n'
```

Для тех же 75 байт Python и JS должны вернуть `true` при `now=1700000000` даже с одним `demo-old` и второй подписью. При добавлении `LF` к телу или `now=1700000301` результат — `false`.

Необязательная отправка в **собственный локальный тестовый приёмник** с фиксированными часами (не маршрут движка). С реальными часами он должен отклонить этот старый запрос:

```bash
printf '%s' "$body" | curl -sS -i http://127.0.0.1:9000/hook \
  -H 'Content-Type: application/json' \
  -H "X-EasyContur-Timestamp: $ts" \
  -H "X-EasyContur-Signature: $primary" \
  -H "X-EasyContur-Signature-Secondary: $secondary" \
  -H 'X-EasyContur-Event: incident' -H 'X-EasyContur-Schema-Version: 1.0' \
  -H 'X-EasyContur-Delivery: 42' -H 'X-EasyContur-Idempotency: delivery-42' \
  -H 'Idempotency-Key: delivery-42' --data-binary @-
```

Исходники для сверки: [маршруты](../engine/app/api/routes_public.py), [схемы](../engine/app/core/events.py), [доступ](../engine/app/api/deps.py), [настройки](../engine/app/config.py), [панель](../engine/app/api/routes_panel.py), [доставка](../engine/app/services/webhook_service.py), [HMAC](../engine/app/core/security.py).
