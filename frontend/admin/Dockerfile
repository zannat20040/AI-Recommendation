# Standard Next.js standalone-output Docker pattern (deps -> builder ->
# runner), matched against next.config.ts's own output:"standalone" setting.
#
# NEXT_PUBLIC_API_URL: confirmed real-checked (grep across src/) to be read
# ONLY inside server-side route.ts handlers (Next.js API routes), never a
# client component -- so it's a plain runtime env var at container-run
# time, NOT a build ARG. Baking it in at image-build time would be wrong
# (and unnecessary) here; a common Next.js Docker mistake this avoids.
#
# node:22.23.4-alpine, not node:20 (2026-10): Node 20 stopped receiving
# security fixes entirely as of the 2026-10-21 advisory -- that release
# also patched a real high-severity RCE, which 20.x can never get fixed
# (host provider's own notice, not hypothetical). Pinned to the exact
# minimum patched build the advisory names (not a floating node:22-alpine
# tag) so this image's base is never silently older than what's actually
# been verified fixed.

FROM node:22.23.4-alpine AS deps
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci

FROM node:22.23.4-alpine AS builder
WORKDIR /app
COPY --from=deps /app/node_modules ./node_modules
COPY . .
RUN npm run build

FROM node:22.23.4-alpine AS runner
WORKDIR /app
ENV NODE_ENV=production
RUN addgroup -S nodejs && adduser -S nextjs -G nodejs

COPY --from=builder /app/.next/standalone ./
COPY --from=builder /app/.next/static ./.next/static
# public/ didn't exist in this project before this deploy work (Docker COPY
# has no "copy if exists" syntax) -- public/.gitkeep added so this COPY is
# never a build-breaking no-op.
COPY --from=builder /app/public ./public

USER nextjs
EXPOSE 3000
ENV PORT=3000
ENV HOSTNAME=0.0.0.0

# 127.0.0.1, NOT localhost -- real-confirmed bug (2026-08-03 deploy-sim):
# this image's /etc/hosts resolves "localhost" to ::1 (IPv6) first, but
# Next.js's standalone server only binds HOSTNAME=0.0.0.0 (IPv4) above --
# `wget http://localhost:3000` gets a real "connection refused" against a
# genuinely healthy, correctly-listening server. 127.0.0.1 sidesteps the
# resolution order entirely.
HEALTHCHECK --interval=10s --timeout=3s --start-period=15s --retries=5 \
    CMD wget -qO- http://127.0.0.1:3000/ >/dev/null 2>&1 || exit 1

CMD ["node", "server.js"]
