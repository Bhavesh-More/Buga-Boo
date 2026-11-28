#!/usr/bin/env bash
# Remove local runs, worktrees, caches, build output and compose volumes. Asks first;
# pass --yes to skip the prompt. Never touches .env or committed traces/.
set -euo pipefail
cd "$(dirname "$0")/.."

if [ "${1:-}" != "--yes" ]; then
  read -r -p "Delete data/, runs/, worktrees/, caches and all bugaboo compose volumes? [y/N] " ans
  [ "$ans" = "y" ] || [ "$ans" = "Y" ] || { echo "aborted"; exit 1; }
fi
docker compose --profile setup --profile build down --volumes --remove-orphans || true
rm -rf data runs worktrees .pytest_cache .mypy_cache .ruff_cache .coverage htmlcov monitor/.next
find . -name __pycache__ -type d -prune -not -path "./.venv/*" -exec rm -rf {} +
echo "clean done"
