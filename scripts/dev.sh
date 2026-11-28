#!/usr/bin/env bash
# Hot-reload dev loop on the host: API (uvicorn --reload), worker, and `next dev`.
# Needs gitea and redis from compose: `docker compose up -d --wait gitea redis`.
set -euo pipefail
cd "$(dirname "$0")/.."

pids=()
cleanup() { kill "${pids[@]}" 2>/dev/null || true; }
trap cleanup EXIT INT TERM

docker compose up -d --wait gitea redis
uv run uvicorn --factory bugaboo.api.app:create_app --reload --port "${API_PORT:-8000}" &
pids+=($!)
uv run python -m bugaboo.worker &
pids+=($!)
BB_API_INTERNAL_URL="http://localhost:${API_PORT:-8000}" pnpm --filter monitor dev &
pids+=($!)
wait
