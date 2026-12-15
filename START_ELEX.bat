@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  where py >nul 2>&1
  if errorlevel 1 (
    python -m venv .venv
  ) else (
    py -3 -m venv .venv
  )
  if not exist ".venv\Scripts\python.exe" goto fail
)
".venv\Scripts\python.exe" -c "import fastapi, uvicorn, sqlalchemy, aiosqlite, pydantic_settings, httpx, networkx, aiofiles, opentelemetry.sdk" >nul 2>&1
if errorlevel 1 (
  ".venv\Scripts\python.exe" -m pip install -r requirements-dev.txt
  if errorlevel 1 goto fail
)
".venv\Scripts\python.exe" run_app.py
if errorlevel 1 goto fail
exit /b 0
:fail
echo Launch failed. Install Python 3.11+ and check the messages above.
pause
exit /b 1
