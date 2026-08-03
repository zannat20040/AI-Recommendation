# VPS deployment (single server, Docker)

Everything runs on one server via `docker-compose.prod.yml`, except the
student widget, which is a static file — not a running service.

Three separate subdomains, all pointing at this VPS's IP, name-routed by
`nginx.conf` (no path-based routing anymore -- see that file's own header
comment). Real domains (2026-08-03), DNS already pointed at this VPS by
Ryan's senior:

| Subdomain | Serves |
|---|---|
| `api-hema.studyuk.today` | Backend API (`/matching/search`, `/widget/...`, etc.) |
| `aicounsellor.studyuk.today` | Admin panel |
| `widget-hema.studyuk.today` | The static `widget.js` file only |

All three also still resolve via the original Dokploy-generated sslip.io
hostnames (HTTP only, no cert) -- kept alongside the real domains in both
Dokploy's Domains tab and `nginx.conf`'s `server_name` lines, not replaced,
so old links keep working. HTTPS (Let's Encrypt) is provisioned per-domain
in Dokploy's Domains tab, terminated by Dokploy's own Traefik in front of
the `nginx` container -- `nginx.conf` itself only ever listens on port 80.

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

## The widget (static file, built automatically)

`nginx`'s own Dockerfile (`nginx/Dockerfile`) builds `frontend/widget` as
part of `docker compose ... up -d --build` -- a Node stage runs `npm ci`
and `npm run build`, then the resulting `dist/widget.js` is baked straight
into the nginx image. No separate manual build step on the VPS anymore --
just re-run the "Bring up the full stack" command below whenever the
widget changes, and nginx picks up the new build on its next deploy.

Embed it on any page with (both are the real subdomains, not the same
domain anymore):

```html
<script src="https://widget-hema.studyuk.today/widget.js" data-api-url="https://api-hema.studyuk.today"></script>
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
docker compose -f docker-compose.prod.yml ps                          # every service healthy
curl https://api-hema.studyuk.today/health                             # backend, direct HTTPS
curl -I https://widget-hema.studyuk.today/widget.js                    # widget served, 200
curl -I https://aicounsellor.studyuk.today/                            # admin panel, direct HTTPS
```

(No `-H "Host: ..."` trick needed anymore -- DNS for all three real domains already points at this VPS and each has its own Let's Encrypt cert provisioned in Dokploy's Domains tab. The old sslip.io hostnames still work too, HTTP only, if you ever need to bypass DNS/cert entirely.)

## Known gaps, out of scope for this deploy pass

- ~~No TLS/HTTPS termination configured yet~~ -- resolved 2026-08-03: all three real domains now have HTTPS via Let's Encrypt, provisioned per-domain in Dokploy's Domains tab (Traefik terminates TLS in front of the `nginx` container; `nginx.conf` itself still only listens on plain port 80).
- No cloud object storage for uploaded PDFs — `pdf_storage_prod` is a local
  Docker volume on this one VPS, not yet the `spaces://` backend
  `docs/schema.sql` already anticipates. Fine for a single-server deploy;
  revisit before any multi-server/cloud-storage migration.
