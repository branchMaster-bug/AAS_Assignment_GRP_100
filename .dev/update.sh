#!/usr/bin/env bash
# Update the environment: upgrades uv itself, re-resolves every dependency to the newest allowed
# version (rewrites uv.lock), syncs .venv, then re-checks and re-tests so a bad upgrade is caught.
# Usage: bash .dev/update.sh            (add --keep-versions to only sync to the existing uv.lock)
set -euo pipefail
cd "$(dirname "$0")/.."
. .dev/lib.sh
ensure_uv
uv self update || echo "uv self update not available for this install method; skipping"
if [ "${1:-}" = "--keep-versions" ]; then
  uv sync
else
  uv lock --upgrade
  uv sync
fi
uv run python -m orchestrate.doctor
uv run pytest
uv export --no-hashes --no-dev -o requirements.txt >/dev/null && echo "requirements.txt refreshed from uv.lock"
echo "Environment updated. Review 'git diff uv.lock' and commit it if the tests above passed."
