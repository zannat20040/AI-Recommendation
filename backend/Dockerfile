# Backend image, shared by both the API service and the Celery worker
# (docker-compose.prod.yml overrides CMD for the worker) -- one image, two
# processes, per Sprint 0/DevOps convention (Celery must run as its own
# process, never inside the API server).
#
# python:3.12-slim (Debian), not alpine -- pymupdf/pillow ship glibc wheels;
# alpine's musl libc is a real, common source of build/runtime friction for
# exactly these two packages.
FROM python:3.12-slim

# tesseract-ocr: pytesseract (app/services/ocr.py) shells out to this SYSTEM
# binary -- OCR_ENABLED defaults true, so this is required, not optional.
# curl: used by this image's own HEALTHCHECK below.
RUN apt-get update && apt-get install -y --no-install-recommends \
    tesseract-ocr \
    curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Dependency layer cached separately from application code -- pyproject.toml
# rarely changes compared to app/, so this layer is reused across most
# rebuilds. No lock file exists in this project (pip install . resolves
# against pyproject.toml's version floors, same as local dev's .venv).
COPY pyproject.toml ./
RUN pip install --no-cache-dir .

COPY app ./app
COPY migrations ./migrations
COPY alembic.ini ./alembic.ini

# Matches app/core/config.py's own default (storage/pdfs, relative to CWD).
# docker-compose.prod.yml mounts a named volume here so uploaded PDFs
# survive a container recreation -- the same persistence concern as
# Postgres/Redis, just easy to miss since it's plain local disk.
RUN mkdir -p /app/storage/pdfs

EXPOSE 8000

HEALTHCHECK --interval=10s --timeout=3s --start-period=15s --retries=5 \
    CMD curl -f http://localhost:8000/health || exit 1

# Migrations run on every boot (alembic upgrade head is idempotent/a no-op
# once applied) before the real server starts -- standard pattern, keeps a
# fresh deploy from serving traffic against a stale schema.
CMD ["sh", "-c", "alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port 8000"]
