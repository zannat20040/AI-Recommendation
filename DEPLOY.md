# VPS deployment (single server, Docker)

Everything runs on one server via `docker-compose.prod.yml`, except the
student widget, which is a static file — not a running service.

## One-time setup

```bash
git clone <repo> && cd AI-Recom
cp .env.prod.example .env.prod
# edit .env.prod with real production values (Pinecone key, Gemini key,
# a freshly generated CRM_SHARED_SECRET, ADMIN_CORS_ORIGINS, etc.)
```

## Build and serve the widget (static file, not a compose service)

Requires **Node >=20** on whatever machine runs this (matches
`frontend/widget/package.json`'s `engines` field and the Node version used
everywhere else in this project — `frontend/admin/Dockerfile`'s three build
stages and `frontend/admin/package.json`'s own `engines` field).

```bash
cd frontend/widget
npm ci
npm run build          # -> dist/widget.js (single embeddable IIFE)
```

`docker-compose.prod.yml`'s `nginx` service bind-mounts `frontend/widget/dist`
directly — nginx picks up a rebuilt `widget.js` on the next request, no
container restart needed. Re-run the two commands above whenever the widget
changes; there is no Docker step for this on purpose (a static file has no
runtime to deploy).

Embed it on any page with:

```html
<script src="https://<your-domain>/widget/widget.js" data-api-url="https://<your-domain>/api"></script>
```

## Bring up the full stack

```bash
docker compose -f docker-compose.prod.yml --env-file .env.prod up -d --build
```

This builds and starts: `postgres`, `redis`, `mongo`, `backend` (runs
`alembic upgrade head` on boot, then `uvicorn`), `celery-worker` (same image
as `backend`, different command — Celery must run as its own process),
`admin-frontend` (Next.js standalone build), and `nginx` (reverse-proxies
`/` to the admin panel, `/api/` to the backend, serves `/widget/widget.js`
directly).

## Verifying a deploy

```bash
docker compose -f docker-compose.prod.yml ps        # every service healthy
curl http://localhost/api/health                     # backend health check, through nginx
curl -I http://localhost/widget/widget.js            # widget served, 200
```

## Known gaps, out of scope for this deploy pass

- No TLS/HTTPS termination configured yet — `nginx.conf` listens on plain
  port 80 only. A real domain + certificate (e.g. Certbot) needs to be
  layered on before this is safe for real student PII in production.
- No cloud object storage for uploaded PDFs — `pdf_storage_prod` is a local
  Docker volume on this one VPS, not yet the `spaces://` backend
  `docs/schema.sql` already anticipates. Fine for a single-server deploy;
  revisit before any multi-server/cloud-storage migration.
