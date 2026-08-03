# VPS deployment (single server, Docker)

Everything runs on one server via `docker-compose.prod.yml`, except the
student widget, which is a static file — not a running service.

Three separate subdomains, all pointing at this VPS's IP, name-routed by
`nginx.conf` (no path-based routing anymore — see that file's own header
comment). Placeholders below (`api.example.com`, `admin.example.com`,
`widget.example.com`) need Riad's real chosen subdomains, find-and-replaced
in `nginx.conf` before deploying:

| Subdomain (placeholder) | Serves |
|---|---|
| `api.example.com` | Backend API (`/matching/search`, `/widget/...`, etc.) |
| `admin.example.com` | Admin panel |
| `widget.example.com` | The static `widget.js` file only |

## One-time setup

```bash
git clone <repo> && cd AI-Recom
cp .env.prod.example .env.prod
# edit .env.prod with real production values (Pinecone key, Gemini key,
# a freshly generated CRM_SHARED_SECRET, RESEND_API_KEY, etc.)
```

**`ADMIN_CORS_ORIGINS`** needs a real value here too, but it's easy to set
it to the wrong thing given the subdomain split above — it is NOT
`admin.example.com` and NOT `widget.example.com`. The admin panel's browser
code never calls the backend directly (confirmed: no client component makes
a fetch to it — every admin data call goes through the admin's own Next.js
server first, server-to-server, which isn't subject to CORS at all). The
*only* real browser-side caller of the backend is the widget's own JS
running on whatever page it's embedded on — so this must be set to that
real embedding page's origin (e.g. `https://shabujglobal.com`), not to
either of this project's own subdomains.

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

Embed it on any page with (both are the real subdomains, not the same
domain anymore):

```html
<script src="https://widget.example.com/widget.js" data-api-url="https://api.example.com"></script>
```

## Bring up the full stack

```bash
docker compose -f docker-compose.prod.yml --env-file .env.prod up -d --build
```

This builds and starts: `postgres`, `redis`, `mongo`, `backend` (runs
`alembic upgrade head` on boot, then `uvicorn`), `celery-worker` (same image
as `backend`, different command — Celery must run as its own process),
`admin-frontend` (Next.js standalone build), and `nginx` (one container,
three name-based virtual hosts — see the subdomain table above).

## Verifying a deploy

```bash
docker compose -f docker-compose.prod.yml ps                        # every service healthy
curl -H "Host: api.example.com" http://localhost/health              # backend, through nginx
curl -H "Host: widget.example.com" -I http://localhost/widget.js     # widget served, 200
curl -H "Host: admin.example.com" -I http://localhost/               # admin panel, through nginx
```

(`-H "Host: ..."` simulates each subdomain before real DNS is pointed at
this VPS — swap for the real domain, no header needed, once DNS is live.)

## Known gaps, out of scope for this deploy pass

- No TLS/HTTPS termination configured yet — `nginx.conf` listens on plain
  port 80 only. A real domain + certificate (e.g. Certbot) needs to be
  layered on before this is safe for real student PII in production.
- No cloud object storage for uploaded PDFs — `pdf_storage_prod` is a local
  Docker volume on this one VPS, not yet the `spaces://` backend
  `docs/schema.sql` already anticipates. Fine for a single-server deploy;
  revisit before any multi-server/cloud-storage migration.
