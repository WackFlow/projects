# Backend + bots production image (EasyContur)
FROM python:3.12.16-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN groupadd --system app \
    && useradd --system --gid app --home-dir /app --shell /usr/sbin/nologin app

WORKDIR /app

COPY engine/requirements.lock /tmp/requirements.lock
RUN pip install --no-cache-dir -r /tmp/requirements.lock

COPY --chown=app:app engine /app/engine
COPY --chown=app:app bots /app/bots

ENV PYTHONPATH=/app:/app/engine
WORKDIR /app/engine
USER app

# Check the Compose entrypoint as the production user without connecting to a DB.
RUN python scripts/run_migrations.py --help > /dev/null

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips=*"]
