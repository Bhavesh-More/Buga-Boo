#!/usr/bin/env bash
# One-time local setup. Safe to re-run. Never overwrites an existing .env.
set -euo pipefail
cd "$(dirname "$0")/.."

command -v uv >/dev/null || { echo "uv is required: https://docs.astral.sh/uv/" >&2; exit 1; }
command -v docker >/dev/null || { echo "Docker is required" >&2; exit 1; }

uv sync --frozen
pnpm install --frozen-lockfile
if [ -d .git ]; then
  uv run pre-commit install --install-hooks >/dev/null
  echo "pre-commit hooks installed"
fi
if [ ! -f .env ]; then
  cp .env.example .env
  echo "created .env from .env.example (replay mode, no API key needed)"
else
  echo ".env already exists, left unchanged"
fi
mkdir -p data/secrets data/traces
echo "setup done. Next: pnpm run up && pnpm run bootstrap"
