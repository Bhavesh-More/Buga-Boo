# syntax=docker/dockerfile:1.7
FROM node:22.21.1-alpine AS deps
RUN corepack enable
WORKDIR /repo
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml ./
COPY monitor/package.json ./monitor/
RUN --mount=type=cache,target=/root/.local/share/pnpm/store \
    pnpm install --frozen-lockfile --filter monitor...

FROM deps AS build
COPY monitor ./monitor
ENV NEXT_TELEMETRY_DISABLED=1
RUN pnpm --filter monitor build

FROM node:22.21.1-alpine AS runtime
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 HOSTNAME=0.0.0.0 PORT=3001
WORKDIR /app
RUN addgroup -S -g 10001 monitor && adduser -S -u 10001 -G monitor monitor
COPY --from=build --chown=monitor:monitor /repo/monitor/.next/standalone ./
COPY --from=build --chown=monitor:monitor /repo/monitor/.next/static ./monitor/.next/static
USER monitor
EXPOSE 3001
CMD ["node", "monitor/server.js"]
