#!/usr/bin/env bash
# Add a public GitHub repository to the local Gitea and wire it for Bugaboo (bot collaborator,
# default-branch protection, webhook). Usage: pnpm run onboard -- <github-url | owner/name> [--name N]
set -euo pipefail
cd "$(dirname "$0")/.."

if [ "$#" -lt 1 ]; then
  echo "usage: pnpm run onboard -- <https://github.com/owner/name | owner/name> [--name NAME]" >&2
  exit 2
fi

docker compose build api >/dev/null
docker compose up -d --wait gitea >/dev/null
docker compose --profile setup run --rm bootstrap python -m bugaboo.forge.onboard "$@"
