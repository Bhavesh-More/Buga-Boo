#!/bin/sh
# Install the project's dependencies from its lockfile, without running any package script.
# Needs network, so the worker runs it in its own container (never the test container).
# Package stores live in the workspace (disk, not the memory-capped tmpfs) and are removed after.
set -eu
cd /workspace
CACHE=/workspace/.bugaboo-install-cache
export HOME=/tmp npm_config_cache="$CACHE/npm" npm_config_ignore_scripts=true
trap 'rm -rf "$CACHE"' EXIT
mkdir -p "$CACHE"
if [ -f package-lock.json ]; then
  npm ci --ignore-scripts --no-audit --no-fund
elif [ -f pnpm-lock.yaml ]; then
  pnpm install --frozen-lockfile --ignore-scripts --store-dir "$CACHE/pnpm"
elif [ -f yarn.lock ]; then
  yarn install --frozen-lockfile --ignore-scripts --cache-folder "$CACHE/yarn"
else
  echo "bb-node-install: no lockfile (package-lock.json, pnpm-lock.yaml or yarn.lock); refusing to resolve versions" >&2
  exit 3
fi
