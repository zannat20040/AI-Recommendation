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
<script src="https://widget.example.com/widget.js" data-api-url="https://api.example.com"></script>
```

## Bring up the full stack (and, on the very first deploy only, create the first admin account)

This admin panel now has real per-user login (2026-08-03) instead of the
old shared secret — universities.py/alumni.py/pdfs.py/admin_submissions_router
all require a real session now. That means a brand-new deploy has an empty
`admin_users` table until someone creates the first account — treat steps 1
through 4 below as ONE continuous action on a first deploy, not "deploy
now, bootstrap whenever": the gap between them is real (every admin-panel
action 401s until step 3 runs), so do them back to back, in one sitting.
It fails *closed*, not open, in the meantime — the public student widget
is completely unaffected throughout, since it never touches this login
system at all.

**1. Deploy:**

```bash
docker compose -f docker-compose.prod.yml --env-file .env.prod up -d --build
```

This builds and starts: `postgres`, `redis`, `mongo`, `backend` (runs
`alembic upgrade head` on boot — which is also what creates the
`admin_roles`/`admin_role_permissions`/`admin_users` tables and seeds the
`admin` role's permissions — then `uvicorn`), `celery-worker` (same image
as `backend`, different command — Celery must run as its own process),
`admin-frontend` (Next.js standalone build), and `nginx` (one container,
three name-based virtual hosts — see the subdomain table above).

**2. Wait for `backend` to report healthy:**

```bash
docker compose -f docker-compose.prod.yml ps
```

**3. First deploy only — create the first admin account** (skip this step
on every later deploy; the table is no longer empty after this runs once):

```bash
docker ps                                              # find the backend container's real name
docker exec -it <backend-container-name> python -m scripts.create_admin_user --email <real-admin-email>
```

You'll be prompted for a password (hidden input, confirmed twice) — never
pass it as a command-line argument, it would land in shell history. This
creates the account with the `admin` role (full access, all 8 real
permissions). Additional staff accounts after this one are created through
the admin panel itself (`/settings/users`), not this script.

**4. Verify — log in for real before considering the deploy done:**

```bash
curl -H "Host: api.example.com" http://localhost/health              # backend, through nginx
curl -H "Host: widget.example.com" -I http://localhost/widget.js     # widget served, 200
curl -H "Host: admin.example.com" -I http://localhost/               # admin panel, through nginx
```

Then open `https://admin.example.com` in a real browser and log in with
the account from step 3 — a real, end-to-end confirmation the whole chain
(backend session issuance, the Next.js login route's HttpOnly cookie,
`middleware.ts`'s session gate, and a real gated page load) actually works,
not just that each container individually boots.

(`-H "Host: ..."` simulates each subdomain before real DNS is pointed at
this VPS — swap for the real domain, no header needed, once DNS is live.)

## Local deploy-simulation testing (not the real VPS deploy)

Testing `docker-compose.prod.yml` locally on a machine that also runs
`docker-compose.yml` (the lightweight Postgres/Redis/Mongo-only dev infra
file `make dev` uses) needs one extra flag the real VPS deploy above never
needs: **always pass an explicit project name.**

Both files define services literally named `postgres`/`redis`/`mongo`, and
neither sets a `container_name` or an explicit project name — Compose's
default project name (derived from the directory, `ai-recom` either way)
makes them collide on the exact same container names. Whichever file you
`up` second silently replaces the other's containers. Real incident,
2026-08-03: a local `docker-compose.prod.yml` deploy-simulation tore down a
running dev backend's Postgres/Redis mid-session — the dev data survived
(named volumes aren't deleted by a plain `down`), but the dev backend's live
connections didn't, producing a confusing hang-then-500 on the next request.

```bash
docker compose -f docker-compose.prod.yml --env-file .env -p ai-recom-prodsim up -d --build
```

`-p ai-recom-prodsim` namespaces every container/volume/network under that
project name instead of the shared default `ai-recom`, so it runs alongside
`docker compose up` (dev infra, default project name) with zero collision.
Tear it down the same way, not a bare `down`:

```bash
docker compose -f docker-compose.prod.yml -p ai-recom-prodsim down
```

This only matters for local testing — the real VPS has no separate dev
compose file running alongside it, so the "Bring up the full stack" command
above (no `-p` flag) is correct as-is for the actual deploy.

## Known gaps, out of scope for this deploy pass

- No TLS/HTTPS termination configured yet — `nginx.conf` listens on plain
  port 80 only. A real domain + certificate (e.g. Certbot) needs to be
  layered on before this is safe for real student PII in production.
- No cloud object storage for uploaded PDFs — `pdf_storage_prod` is a local
  Docker volume on this one VPS, not yet the `spaces://` backend
  `docs/schema.sql` already anticipates. Fine for a single-server deploy;
  revisit before any multi-server/cloud-storage migration.
