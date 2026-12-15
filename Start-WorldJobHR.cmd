@echo off
setlocal
cd /d "%~dp0" || exit /b 1
where uv >nul 2>nul
if errorlevel 1 (
    echo Please install uv, then reopen this terminal. See README.md.
    goto fail
)
uv sync --locked --python 3.12 || goto fail
set "PY=.venv\Scripts\python.exe"
if not exist ".env" if not defined DATABASE_URL (
    "%PY%" manage.py init || goto fail
)
if exist ".runtime\postgres\PG_VERSION" if not defined DATABASE_URL (
    "%PY%" manage.py db-start || goto fail
)
"%PY%" manage.py doctor || goto fail
echo Open http://127.0.0.1:8787 after startup. Press Ctrl+C to stop the server.
"%PY%" manage.py serve
exit /b %errorlevel%
:fail
echo Check README.md and docs\operations.md.
pause
exit /b 1
