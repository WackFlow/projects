# STATE

- Начато: 2026-12-14
- Фаза: реализация завершена, verify зелёный
- Что уже работает:
  - Движок FastAPI: L0–L2 конвейер, YAML-правила на pymorphy3, детектор ссылок, LLM-судья (кеш, маскирование ПДн, таймаут, откат), инциденты, статистика, команды, панель, суперадминка, API-ключи, вебхуки с HMAC, интеграции VK/Max.
  - Telegram Модератор, Конфигуратор, Поддержка; адаптеры VK и Max.
  - Веб: лендинг, Playground, панель, суперадминка; типы сгенерированы из OpenAPI.
  - Alembic: upgrade → downgrade → upgrade.
- Метрики holdout (`engine/corpus/holdout.jsonl`, 190 сообщений, 40 безопасных):
  - FP на безопасных: 0/40 (0.0%)
  - recall: PHISHING 1.00, RECRUITMENT 1.00, SCAM 1.00, SPAM 1.00, TOXICITY 1.00
- Тесты: engine 23 passed, bots 15 passed; ruff/format/basedpyright/biome/tsc/vite build — зелёные; smoke через xh — block/allow.
- Последний зелёный коммит: см. git log
- Следующий шаг: заполнить `.env` токенами трёх ботов и LLM, проверить живой Telegram (privacy mode off, права админа) и при необходимости поднять пороги в `corpus/thresholds.json`.
- Блокеры: нет; живые токены и тестовая супергруппа — на стороне владельца.

## Заметки
- Локальный Postgres 18 поднят через `ws db start postgres` (localhost:5432, postgres без пароля).
- Python 3.12 в `hacaton/.venv` (uv); драйвер runtime — asyncpg, Alembic — psycopg (Windows Proactor + psycopg async несовместимы).
- LLM по умолчанию NanoGPT/OpenAI-совместимый; ключ задаётся в `.env` или в панели (шифруется в БД).
- RDAP/раскрытие сокращателей — с таймаутами и кешем; RDAP выключен флагом `ENABLE_RDAP`.
