#!/bin/sh
# Install the project's dependencies from its lockfile, without running any package script.
# Needs network, so the worker runs it in its own container (never the test container).
set -eu
cd /workspace
export HOME=/tmp npm_config_cache=/tmp/.npm npm_config_ignore_scripts=true
if [ -f package-lock.json ]; then
  exec npm ci --ignore-scripts --no-audit --no-fund
elif [ -f pnpm-lock.yaml ]; then
  exec pnpm install --frozen-lockfile --ignore-scripts --store-dir /tmp/.pnpm-store
elif [ -f yarn.lock ]; then
  exec yarn install --frozen-lockfile --ignore-scripts --cache-folder /tmp/.yarn-cache
fi
echo "bb-node-install: no lockfile (package-lock.json, pnpm-lock.yaml or yarn.lock); refusing to resolve versions" >&2
exit 3
