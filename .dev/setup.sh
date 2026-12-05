#!/usr/bin/env bash
# First-time setup: installs uv if missing, creates .venv from pyproject.toml / uv.lock,
# checks the environment, regenerates data, runs the tests and one strict end-to-end run.
# Usage: bash .dev/setup.sh
set -euo pipefail
cd "$(dirname "$0")/.."
. .dev/lib.sh
ensure_uv
echo "--- create .venv (Python from .python-version) and install pinned packages; writes uv.lock on the first run"
uv sync
uv run python -m orchestrate.doctor
echo "--- regenerate synthetic data"
uv run python data/make_synthetic.py
echo "--- tests"
uv run pytest
echo "--- batch run (strict: fails rather than falling back to CSV/SQLite)"
uv run python - <<'PY'
import sys
from common.config import load_config
from orchestrate.run_pipeline import run_batch
r = run_batch(load_config({"storage": {"strict": True}, "logging": {"echo": False}}))
sys.stdout.write("run %s: %s %s\n" % (r["run_id"], r["status"], r["error"]))
sys.stdout.write("engines: %s\n" % r["manifest"]["engines"])
sys.exit(0 if r["status"] == "COMPLETED" else 2)
PY
echo "Done. Commit uv.lock. Update later with: bash .dev/update.sh"
