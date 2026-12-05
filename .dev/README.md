# .dev

Tooling for the environment. Everything is driven by `pyproject.toml` (what we depend on), `.python-version` (which Python) and `uv.lock` (exact versions, created by the first setup and committed).

| Script | When | What it does |
|---|---|---|
| `setup.sh` / `setup.ps1` / `setup.bat` | once, at the start | installs uv if missing, creates `.venv`, installs pinned packages, runs the environment check, regenerates data, runs tests, runs the pipeline in strict mode (Parquet and DuckDB required) |
| `update.sh` / `update.ps1` / `update.bat` | whenever you want newer packages | upgrades uv, re-resolves dependencies (`uv lock --upgrade`), syncs `.venv`, re-runs the check and tests, refreshes `requirements.txt`; `--keep-versions` / `-KeepVersions` only syncs to the existing lock |

Run from the project root: `bash .dev/setup.sh` or `bash .dev/update.sh`.

Windows cmd: `.dev\setup.bat` and `.dev\update.bat` (use `--keep-versions` to skip the upgrade). The `.bat` files call `lib.bat` to install uv if needed.
