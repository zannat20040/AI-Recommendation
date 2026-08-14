# VPS deployment (single server, Docker)

Everything runs on one server via `docker-compose.prod.yml`, except the
student widget, which is a static file — not a running service.

Three separate subdomains, all pointing at this VPS's IP, name-routed by
`nginx.conf` (no path-based routing anymore — see that file's own header
comment). Deployed via **Dokploy**, using its free auto-generated `sslip.io`
hostnames (HTTP only, no custom domain/DNS needed) — one Dokploy Domain entry
per subdomain below, each routed to the `nginx` container's internal port 80
by Dokploy's own Traefik (which owns the VPS's real 80/443; `nginx` itself
publishes no host port — see `docker-compose.prod.yml`'s `nginx` service
comment). The real current hostnames (from `nginx.conf`'s own header
comment — check there first, they regenerate if the Dokploy service is ever
recreated):

| Subdomain | Serves |
|---|---|
| `hema-projects-ai-recommendation-iqtoxk-c99164-200-97-165-1.sslip.io` | Backend API (`/matching/search`, `/widget/...`, etc.) |
| `hema-projects-ai-recommendation-iqtoxk-caa38c-200-97-165-1.sslip.io` | Admin panel |
| `hema-projects-ai-recommendation-iqtoxk-0c410f-200-97-165-1.sslip.io` | The static `widget.js` file only |

## One-time setup

```bash
git clone <repo> && cd AI-Recom
cp .env.prod.example .env.prod
# edit .env.prod with real production values (Pinecone key, Gemini key,
# a freshly generated CRM_SHARED_SECRET, RESEND_API_KEY, etc.)

ln -s .env.prod .env
# docker-compose.prod.yml's backend/celery-worker/admin-frontend services
# each set `env_file: .env` (a literal filename) to load real values INTO
# the container's environment -- a completely separate mechanism from the
# `--env-file .env.prod` flag used below, which only feeds Compose's own
# ${VAR} substitution inside the compose YAML itself. Without this symlink,
# those three containers start with none of the real env vars set.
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

Embed it on any page with (both are the real subdomains from the table
above, not the same domain anymore):

```html
<script
  src="https://hema-projects-ai-recommendation-iqtoxk-0c410f-200-97-165-1.sslip.io/widget.js"
  data-api-url="https://hema-projects-ai-recommendation-iqtoxk-c99164-200-97-165-1.sslip.io"
></script>
```

## Bring up the full stack

This admin panel has real per-user login (2026-08-03) instead of the old
shared secret — universities.py/alumni.py/pdfs.py/admin_submissions_router
all require a real session now. A brand-new deploy needs the very first
admin account to exist before anyone can log in — this is now fully
automatic: **before your very first deploy**, set `BOOTSTRAP_ADMIN_EMAIL`
and `BOOTSTRAP_ADMIN_PASSWORD` in `.env.prod` (see `.env.prod.example`'s
own comment). Migration `a1c7e5f92d34` seeds that one account as part of
the boot sequence below — no separate manual step, no docker-exec command.
If you forget to set them, the deploy fails loudly (backend container
won't come up clean) rather than silently leaving no way to ever log in.

**One-time step for THIS deploy only** (backend/celery-worker switching to a
non-root `appuser`, UID 10001): if `pdf_storage_prod` already exists from a
prior deploy, its files are still owned by `root` from every PDF uploaded
under the old root-user setup. Fix its ownership BEFORE bringing the new
containers up, or new PDF uploads will fail with a permission-denied error:

```bash
docker run --rm -v pdf_storage_prod:/data busybox chown -R 10001:10001 /data
```

A brand-new deployment (no existing `pdf_storage_prod` volume) needs no such
step — Docker populates a new named volume straight from the image, `appuser`
ownership included.

**1. Deploy:**

```bash
docker compose -f docker-compose.prod.yml --env-file .env.prod up -d --build
```

This builds and starts: `postgres`, `redis`, `mongo`, `backend` (runs
`alembic upgrade head` on boot — which creates the `admin_roles`/
`admin_role_permissions`/`admin_users` tables, seeds the `admin` role's
permissions, and seeds the one bootstrap account from the env vars above —
then `uvicorn`), `celery-worker` (same image as `backend`, different
command — Celery must run as its own process), `admin-frontend` (Next.js
standalone build), and `nginx` (one container, three name-based virtual
hosts — see the subdomain table above).

**2. Wait for `backend` to report healthy:**

```bash
docker compose -f docker-compose.prod.yml ps
```

If it's not healthy, check `docker compose -f docker-compose.prod.yml logs
backend` first — a missing/blank `BOOTSTRAP_ADMIN_EMAIL`/
`BOOTSTRAP_ADMIN_PASSWORD` on a genuinely first-ever deploy shows up here
as a loud migration failure, not a silent skip.

**3. Verify — log in for real before considering the deploy done:**

These run from ON the VPS itself, hitting `nginx` directly on its container
network rather than through Dokploy's Traefik/the public sslip.io hostnames
(so no real Host-header simulation is needed the way a placeholder-domain
setup would need — nginx still name-routes on the real hostnames below):

```bash
curl -H "Host: hema-projects-ai-recommendation-iqtoxk-c99164-200-97-165-1.sslip.io" http://localhost/health   # backend, through nginx
curl -H "Host: hema-projects-ai-recommendation-iqtoxk-0c410f-200-97-165-1.sslip.io" -I http://localhost/widget.js  # widget served, 200
curl -H "Host: hema-projects-ai-recommendation-iqtoxk-caa38c-200-97-165-1.sslip.io" -I http://localhost/       # admin panel, through nginx
```

Then open `https://hema-projects-ai-recommendation-iqtoxk-caa38c-200-97-165-1.sslip.io`
in a real browser and log in with the `BOOTSTRAP_ADMIN_EMAIL`/
`BOOTSTRAP_ADMIN_PASSWORD` you set — a real, end-to-end confirmation the
whole chain (backend session issuance, the Next.js login route's HttpOnly
cookie, `middleware.ts`'s session gate, and a real gated page load) actually
works, not just that each container individually boots. **Immediately after
this first login**, create your real personal account via
`/settings/user-management` and disable the bootstrap account (toggle
`is_active` off on that same page) — it's a one-time credential, not meant
for ongoing use. Additional staff accounts after that are created through
the admin panel itself, same page.

(If the sslip.io hostnames above ever change — e.g. the Dokploy service is
recreated — re-check `nginx.conf`'s own header comment for the current real
values before reusing these commands.)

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
