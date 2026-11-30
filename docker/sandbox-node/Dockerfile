# syntax=docker/dockerfile:1.7
# Test image for JavaScript and TypeScript repositories (jest or vitest). Same rules as the
# Python image: started by the worker with --network none, caps, a timeout, no secrets and a
# read-only root. The one exception is `bb-node-install`, run before any project code, with
# --ignore-scripts and a frozen lockfile (see SAFETY.md, "Languages").
FROM node:22.11.0-bookworm-slim
RUN npm install --global --no-audit --no-fund pnpm@9.15.0 yarn@1.22.22 \
 && groupadd --system --gid 10002 sandbox \
 && useradd --system --uid 10002 --gid sandbox --home-dir /workspace --shell /usr/sbin/nologin sandbox \
 && mkdir -p /workspace && chown sandbox:sandbox /workspace
COPY bb-node-test.mjs /usr/local/bin/bb-node-test
COPY bb-node-install.sh /usr/local/bin/bb-node-install
RUN chmod 0755 /usr/local/bin/bb-node-test /usr/local/bin/bb-node-install
ENV NODE_ENV=test CI=1 npm_config_update_notifier=false
WORKDIR /workspace
USER sandbox
CMD ["bb-node-test"]
