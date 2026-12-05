# First-time setup with uv (Windows PowerShell). Usage: powershell -ExecutionPolicy Bypass -File .dev\setup.ps1
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
. .dev\lib.ps1
Ensure-Uv
uv sync
uv run python -m orchestrate.doctor
uv run python data/make_synthetic.py
uv run pytest
uv run python -c "import sys; from common.config import load_config; from orchestrate.run_pipeline import run_batch; r=run_batch(load_config({'storage':{'strict':True},'logging':{'echo':False}})); sys.stdout.write('run %s: %s %s\n'%(r['run_id'],r['status'],r['error'])); sys.stdout.write('engines: %s\n'%r['manifest']['engines']); sys.exit(0 if r['status']=='COMPLETED' else 2)"
Write-Host "Done. Commit uv.lock. Update later with: .dev\update.ps1"
