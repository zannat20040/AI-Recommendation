# Standard Next.js standalone-output Docker pattern (deps -> builder ->
# runner), matched against next.config.ts's own output:"standalone" setting.
#
# NEXT_PUBLIC_API_URL: confirmed real-checked (grep across src/) to be read
# ONLY inside server-side route.ts handlers (Next.js API routes), never a
# client component -- so it's a plain runtime env var at container-run
# time, NOT a build ARG. Baking it in at image-build time would be wrong
# (and unnecessary) here; a common Next.js Docker mistake this avoids.

FROM node:20-alpine AS deps
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci

FROM node:20-alpine AS builder
WORKDIR /app
COPY --from=deps /app/node_modules ./node_modules
COPY . .
RUN npm run build

FROM node:20-alpine AS runner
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

HEALTHCHECK --interval=10s --timeout=3s --start-period=15s --retries=5 \
    CMD wget -qO- http://localhost:3000/ >/dev/null 2>&1 || exit 1

CMD ["node", "server.js"]
