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
# rebuilds. constraints.txt holds the tested versions, so a rebuild never
# pulls in a newer release by itself.
COPY pyproject.toml constraints.txt ./
# pycountry/locales/ is ~18.6MB (92.5%) of pycountry's real installed size --
# 163 languages' translated country names, confirmed unused: app/services/
# countries.py's validate_country_name() only ever reads the canonical
# English .name via .lookup()/.search_fuzzy(), never .translations() or any
# locale-aware API. pycountry/databases/ (the real ISO 3166 data those calls
# actually use, ~1.4MB) is untouched. Real weight audit, 2026-08-09.
# Whole-command retry loop, pip's own cache kept ON during install (NOT
# --no-cache-dir here): raising --timeout alone (first attempt at this,
# 2026-10-24) was not enough -- confirmed live, same day, a later deploy:
# a 3.8MB package stalled mid-download (180s+ with under 1MB transferred)
# and still timed out despite --timeout 100 already in place, because
# pip's --retries only covers a failed CONNECTION ATTEMPT, not a stall
# mid-stream once a download is already in progress. Re-running the whole
# `pip install` after a real failure, with pip's download cache left on
# across attempts, means packages that already finished on a prior attempt
# are NOT re-fetched -- only whatever actually failed gets retried. Cache
# is purged at the end so the final image is the same size as before.
RUN ok=0; \
    for attempt in 1 2 3; do \
        pip install --timeout 100 --retries 5 -c constraints.txt . && { ok=1; break; }; \
        echo "pip install attempt $attempt failed, retrying in 15s..." >&2; \
        sleep 15; \
    done; \
    [ "$ok" = "1" ] || exit 1; \
    pip cache purge \
    && find /usr/local/lib -type d -path "*/pycountry/locales" -exec rm -rf {} +

COPY app ./app
COPY migrations ./migrations
COPY alembic.ini ./alembic.ini
# scripts/create_admin_user.py (RBAC bootstrap, see DEPLOY.md) needs to run
# INSIDE this container -- postgres has no port exposed to the host at all
# (docker-compose.prod.yml), so it's the only place this script can reach
# the real production DATABASE_URL. Other one-off scripts in this
# directory (pull_prod_data.py, migrate_pinecone_to_dev_account.py) were
# never baked in since both are designed to run from a local dev machine
# instead -- this one is genuinely different.
COPY scripts ./scripts

# Matches app/core/config.py's own default (storage/pdfs, relative to CWD).
# docker-compose.prod.yml mounts a named volume here so uploaded PDFs
# survive a container recreation -- the same persistence concern as
# Postgres/Redis, just easy to miss since it's plain local disk.
RUN mkdir -p /app/storage/pdfs

# Non-root user (least-privilege) -- fixed UID 10001, deliberately outside
# the common 1000 range in case a host bind mount is ever added later. Must
# come after apt-get/pip install (both need root to write system paths) and
# after mkdir (chown needs the directory to already exist). See DEPLOY.md
# for the one-time volume-ownership fix this requires on an EXISTING
# deployment's pdf_storage_prod volume (a fresh deployment needs no such
# step -- Docker populates a new named volume from the image, appuser
# ownership included).
RUN groupadd -g 10001 appuser && useradd -g 10001 -u 10001 -d /app -s /usr/sbin/nologin appuser \
    && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000

HEALTHCHECK --interval=10s --timeout=3s --start-period=15s --retries=5 \
    CMD curl -f http://localhost:8000/health || exit 1

# Migrations run on every boot (alembic upgrade head is idempotent/a no-op
# once applied) before the real server starts -- standard pattern, keeps a
# fresh deploy from serving traffic against a stale schema.
CMD ["sh", "-c", "alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port 8000"]
