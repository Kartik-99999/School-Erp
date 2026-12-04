# syntax=docker/dockerfile:1
# Backend (FastAPI, async) — gunicorn + uvicorn workers, non-root.
# python:3.12-slim-bookworm is multi-arch (ARM64/x86) and matches CI + local dev.
# Build context = repo ROOT (the image needs backend/ AND db/schema.sql for the bring-up job):
#   docker build -f backend/Dockerfile -t <registry>/erp-backend:<tag> .
FROM python:3.12-slim-bookworm

# WeasyPrint (PDF receipts / report cards) renders via Pango/cairo/gdk-pixbuf at runtime.
# Without these the app still boots (WeasyPrint is imported lazily and fails closed -> PDF
# endpoints 503); install them so PDFs work. Names are for Debian 12 (bookworm).
# Upgrade first so base-image CVEs with published backports land (S15);
# install WeasyPrint's runtime libs after (Pango/cairo names are bookworm's).
RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends \
        libpango-1.0-0 libpangocairo-1.0-0 libcairo2 libgdk-pixbuf-2.0-0 \
        libffi8 shared-mime-info fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Dependencies first (layer cache). Paths are backend/* because the context is the repo root.
COPY backend/requirements.txt ./requirements.txt
RUN pip install --upgrade pip setuptools && pip install -r requirements.txt

# Application code + DB bring-up assets (schema.sql lives at db/).
COPY backend/ ./
COPY db/ ./db/

# Run as a non-root user.
RUN useradd -u 1001 -m appuser && chown -R appuser:appuser /app
USER appuser

# gunicorn process manager + uvicorn (ASGI/async) workers. Tune count via WEB_CONCURRENCY.
ENV PORT=8000 WEB_CONCURRENCY=4
EXPOSE 8000
# /readyz (not /health): traffic only flows once the DB answers AND the schema is at
# the Alembic head, so freshly deployed containers wait for migrations.
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
  CMD python -c "import json,urllib.request; d=json.load(urllib.request.urlopen('http://127.0.0.1:8000/readyz')); raise SystemExit(0 if d.get('ready') else 1)"
CMD ["sh", "-c", "exec gunicorn app.main:app -c gunicorn.conf.py -k uvicorn.workers.UvicornWorker -w ${WEB_CONCURRENCY} -b 0.0.0.0:${PORT} --timeout 120 --graceful-timeout 30 --keep-alive 5 --access-logfile - --error-logfile -"]
