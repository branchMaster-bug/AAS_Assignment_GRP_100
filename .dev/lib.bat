@echo off
rem Helper: call lib.bat ensure_uv   (installs uv if it is not on PATH)
if /i "%~1"=="ensure_uv" goto :ensure_uv
exit /b 0
:ensure_uv
where uv >nul 2>nul
if %errorlevel%==0 goto :show
echo uv not found; installing it (https://docs.astral.sh/uv/)
powershell -NoProfile -ExecutionPolicy ByPass -Command "irm https://astral.sh/uv/install.ps1 | iex" || exit /b 1
set "PATH=%USERPROFILE%\.local\bin;%PATH%"
:show
uv --version
exit /b %errorlevel%
