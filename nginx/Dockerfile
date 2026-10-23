# Multi-stage build: stage 1 builds the static widget bundle (previously a
# separate manual "cd frontend/widget && npm ci && npm run build" step per
# DEPLOY.md, bind-mounted into nginx from frontend/widget/dist) so it's now
# produced automatically by "docker compose up -d --build", no host-level
# npm/node needed on the VPS. nginx.conf itself is still bind-mounted
# separately in docker-compose.prod.yml since it changes far more often
# than the widget bundle. node:22.23.4-alpine matches package.json's
# engines field and the node version used elsewhere in this project (see
# frontend/admin/Dockerfile) -- not node:20 (2026-10): Node 20 stopped
# receiving security fixes entirely as of the 2026-10-21 advisory, which
# also patched a real high-severity RCE 20.x can never get fixed (host
# provider's own notice). Pinned to the exact minimum patched build named
# in the advisory, not a floating node:22-alpine tag.

FROM node:22.23.4-alpine AS widget-builder
WORKDIR /widget
COPY frontend/widget/package.json frontend/widget/package-lock.json ./
RUN npm ci
COPY frontend/widget/ ./
RUN npm run build

FROM nginx:alpine
COPY --from=widget-builder /widget/dist /usr/share/nginx/widget
