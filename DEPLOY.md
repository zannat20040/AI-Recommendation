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
<script src="https://widget-hema.studyuk.today/widget.js" data-api-url="https://api-hema.studyuk.today"></script>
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

This deploy uses a fresh `pdf_storage_prod_v2` volume (renamed from
`pdf_storage_prod`) so Docker creates it new, with correct `appuser` (UID
10001) ownership from the start — no manual chown needed. The old
`pdf_storage_prod` volume, if it exists from a prior deploy, is simply left
unmounted; nothing reads from it anymore.

**1. Deploy:**

```bash
docker compose -f docker-compose.prod.yml --env-file .env.prod up -d --build
```

This builds and starts: `postgres`, `redis`, `backend` (runs
`alembic upgrade head` on boot — which creates the `admin_roles`/
`admin_role_permissions`/`admin_users` tables, seeds the `admin` role's
permissions, and seeds the one bootstrap account from the env vars above —
then `uvicorn`), `celery-worker` (same image as `backend`, different
command — Celery must run as its own process, `--pool=solo`, consumes the
default queue: scrape/cutover/purge/etc.), `celery-worker-migration`
(same image again, `--pool=prefork --concurrency=1`, consumes only the
`embedding_migration` queue — a separate worker specifically so
`POST /embedding-migration/cancel` can actually terminate a wedged run,
which Celery's `revoke(terminate=True)` cannot do under `--pool=solo`;
see that compose service's own comment), `admin-frontend` (Next.js
standalone build), and `nginx` (one container, three name-based virtual
hosts — see the subdomain table above).

**2. Wait for `backend` to report healthy:**

```bash
docker compose -f docker-compose.prod.yml ps                          # every service healthy
curl https://api-hema.studyuk.today/health                             # backend, direct HTTPS
curl -I https://widget-hema.studyuk.today/widget.js                    # widget served, 200
curl -I https://aicounsellor.studyuk.today/                            # admin panel, direct HTTPS
```

(No `-H "Host: ..."` trick needed anymore -- DNS for all three real domains already points at this VPS and each has its own Let's Encrypt cert provisioned in Dokploy's Domains tab. The old sslip.io hostnames still work too, HTTP only, if you ever need to bypass DNS/cert entirely.)

If it's not healthy, check `docker compose -f docker-compose.prod.yml logs
backend` first — a missing/blank `BOOTSTRAP_ADMIN_EMAIL`/
`BOOTSTRAP_ADMIN_PASSWORD` on a genuinely first-ever deploy shows up here
as a loud migration failure, not a silent skip.

**3. Verify — log in for real before considering the deploy done:**

These run from ON the VPS itself, hitting `nginx` directly on its container
network rather than through Dokploy's Traefik/the public hostnames (so no
real Host-header simulation is needed the way a placeholder-domain setup
would need — nginx still name-routes on the real hostnames below):

```bash
curl -H "Host: api-hema.studyuk.today" http://localhost/health          # backend, through nginx
curl -H "Host: widget-hema.studyuk.today" -I http://localhost/widget.js  # widget served, 200
curl -H "Host: aicounsellor.studyuk.today" -I http://localhost/          # admin panel, through nginx
```

Then open `https://aicounsellor.studyuk.today`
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

(The old sslip.io hostnames still work too for all the commands above, HTTP
only -- see `nginx.conf`'s own `server_name` lines for the current exact
values if the Dokploy service is ever recreated.)

## Ongoing deploys: GitHub Actions (2026-10)

`.github/workflows/deploy.yml` SSHes into the VPS and runs the exact
`docker compose -f docker-compose.prod.yml --env-file .env.prod up -d
--build` command above, automatically on every push to `main` (and
on-demand via the Actions tab's "Run workflow" button, no new commit
needed). This replaces Dokploy's own git-webhook deploy -- that webhook's
payload URL started returning a bare `301` with no usable redirect target
(confirmed independent of GitHub: `curl` against the exact same URL
reproduces it), a Dokploy/infra-side failure no code change here could
fix. The webhook can be left in place (GitHub just shows failed
deliveries, harmless) or deleted from this repo's Settings > Webhooks --
either way, this workflow is now the real deploy path.

**One-time setup** (repo Settings > Secrets and variables > Actions > "New
repository secret" -- paste-only, no server command needed to add these):

| Secret | Value |
|---|---|
| `DEPLOY_SSH_HOST` | the VPS's hostname or IP |
| `DEPLOY_SSH_USER` | the SSH user to connect as |
| `DEPLOY_SSH_KEY` | that user's private key, full file contents (BEGIN/END lines included) |
| `DEPLOY_SSH_PORT` | optional, defaults to 22 |
| `DEPLOY_PATH` | absolute path on the VPS to **the same repo clone Dokploy's own compose project already uses** (must already contain `docker-compose.prod.yml` + `.env.prod`) -- a second, independent clone running the same compose project name would fight the first over container names/ports |

Once these are set, every push to `main` deploys itself -- no one needs
VPS/Dokploy dashboard access for routine deploys again, only for this
one-time secret setup.

## Local deploy-simulation testing (not the real VPS deploy)

Testing `docker-compose.prod.yml` locally on a machine that also runs
`docker-compose.yml` (the lightweight Postgres/Redis-only dev infra
file `make dev` uses) needs one extra flag the real VPS deploy above never
needs: **always pass an explicit project name.**

Both files define services literally named `postgres`/`redis`, and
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

**To actually open the result in a browser** (2026-10): `nginx` has no host
port published in `docker-compose.prod.yml` by design — on the real VPS,
Dokploy's own Traefik owns 80/443 and routes to it internally, and there's
no Traefik running on a bare local machine. `docker-compose.prod.local-override.yml`
(never referenced by `deploy.yml` or the real deploy command above) adds
just a host port for this case:

```bash
docker compose -f docker-compose.prod.yml -f docker-compose.prod.local-override.yml \
  --env-file .env -p ai-recom-prodsim up -d
```

`nginx.conf` routes by `Host` header, not by path, so `http://localhost:8080`
alone won't match any of the real `server_name` lines — add a hosts-file
entry for whichever real subdomain you need (e.g. `127.0.0.1
aicounsellor.studyuk.today`) and visit `http://aicounsellor.studyuk.today:8080`,
or pass an explicit `Host:` header with `curl`.

## Known gaps, out of scope for this deploy pass

- ~~No TLS/HTTPS termination configured yet~~ -- resolved 2026-08-03: all three real domains now have HTTPS via Let's Encrypt, provisioned per-domain in Dokploy's Domains tab (Traefik terminates TLS in front of the `nginx` container; `nginx.conf` itself still only listens on plain port 80).
- No cloud object storage for uploaded PDFs — `pdf_storage_prod_v2` is a
  local Docker volume on this one VPS, not yet the `spaces://` backend
  `docs/schema.sql` already anticipates. Fine for a single-server deploy;
  revisit before any multi-server/cloud-storage migration.
