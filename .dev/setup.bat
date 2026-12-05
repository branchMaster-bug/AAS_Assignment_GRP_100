@echo off
rem First-time setup with uv (Windows cmd). Double-click or run: .dev\setup.bat
setlocal
cd /d "%~dp0.."
call "%~dp0lib.bat" ensure_uv || goto :fail
echo --- create .venv and install pinned packages (writes uv.lock on the first run)
uv sync || goto :fail
uv run python -m orchestrate.doctor || goto :fail
echo --- regenerate synthetic data
uv run python data/make_synthetic.py || goto :fail
echo --- tests
uv run pytest || goto :fail
echo --- batch run (strict: fails rather than falling back to CSV/SQLite)
uv run python -c "import sys; from common.config import load_config; from orchestrate.run_pipeline import run_batch; r=run_batch(load_config({'storage':{'strict':True},'logging':{'echo':False}})); sys.stdout.write('run %%s: %%s %%s\n'%%(r['run_id'],r['status'],r['error'])); sys.stdout.write('engines: %%s\n'%%r['manifest']['engines']); sys.exit(0 if r['status']=='COMPLETED' else 2)" || goto :fail
echo Done. Commit uv.lock. Update later with: .dev\update.bat
exit /b 0
:fail
echo.
echo Setup stopped because a step failed (see the message above).
exit /b 1
