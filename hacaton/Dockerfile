# Backend + bots production image (EasyContur)
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN groupadd --system app \
    && useradd --system --gid app --home-dir /app --shell /usr/sbin/nologin app

WORKDIR /app

RUN pip install --no-cache-dir \
    "fastapi>=0.115" \
    "uvicorn[standard]>=0.30" \
    "pydantic>=2.8" \
    "pydantic-settings>=2.4" \
    "sqlalchemy[asyncio]>=2.0" \
    "asyncpg>=0.29" \
    "psycopg[binary]>=3.2" \
    "alembic>=1.13" \
    "pymorphy3>=2.0" \
    "pymorphy3-dicts-ru" \
    "pyyaml>=6.0" \
    "httpx>=0.27" \
    "python-dotenv>=1.0" \
    "cryptography>=43" \
    "redis>=5.0" \
    "aiogram>=3.15"

COPY --chown=app:app engine /app/engine
COPY --chown=app:app bots /app/bots

ENV PYTHONPATH=/app:/app/engine
WORKDIR /app/engine
USER app

EXPOSE 8000

CMD ["sh", "-c", "alembic -c alembic.ini upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips='*'"]
