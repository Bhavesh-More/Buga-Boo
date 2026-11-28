#!/usr/bin/env bash
# Idempotent forge bootstrap: admin (inside the Gitea container, since Gitea has no API for
# the first admin), then bot user, token, seeded repo, scenario branches, webhook and branch
# protection through the API (src/bugaboo/forge/bootstrap.py).
set -euo pipefail
cd "$(dirname "$0")/.."

docker compose build api >/dev/null
docker compose up -d --wait gitea >/dev/null

# shellcheck disable=SC2016 # expanded inside the container from its own environment
docker compose exec -T gitea sh -ec '
  if gitea admin user list --admin | awk "NR>1 {print \$2}" | grep -qx "$BB_ADMIN_USER"; then
    echo "admin $BB_ADMIN_USER exists"
  else
    gitea admin user create --admin --username "$BB_ADMIN_USER" --password "$BB_ADMIN_PASSWORD" \
      --email "$BB_ADMIN_EMAIL" --must-change-password=false >/dev/null
    echo "admin $BB_ADMIN_USER created"
  fi
'

docker compose --profile setup run --rm bootstrap
