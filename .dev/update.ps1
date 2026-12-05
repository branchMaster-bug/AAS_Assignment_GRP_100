# Update the environment (Windows). Usage: powershell -ExecutionPolicy Bypass -File .dev\update.ps1 [-KeepVersions]
param([switch]$KeepVersions)
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
. .dev\lib.ps1
Ensure-Uv
try { uv self update } catch { Write-Host "uv self update not available; skipping" }
if (-not $KeepVersions) { uv lock --upgrade }
uv sync
uv run python -m orchestrate.doctor
uv run pytest
uv export --no-hashes --no-dev -o requirements.txt | Out-Null
Write-Host "Environment updated. Review the uv.lock diff and commit it if the tests passed."
