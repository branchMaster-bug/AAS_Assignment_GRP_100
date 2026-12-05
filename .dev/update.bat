@echo off
rem Update the environment (Windows cmd). Run: .dev\update.bat   or   .dev\update.bat --keep-versions
setlocal
cd /d "%~dp0.."
call "%~dp0lib.bat" ensure_uv || goto :fail
uv self update || echo uv self update not available for this install method; skipping
if /i "%~1"=="--keep-versions" (
  uv sync || goto :fail
) else (
  uv lock --upgrade || goto :fail
  uv sync || goto :fail
)
uv run python -m orchestrate.doctor || goto :fail
uv run pytest || goto :fail
uv export --no-hashes --no-dev -o requirements.txt >nul && echo requirements.txt refreshed from uv.lock
echo Environment updated. Review the uv.lock diff and commit it if the tests passed.
exit /b 0
:fail
echo.
echo Update stopped because a step failed (see the message above).
exit /b 1
