@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Python virtual environment not found. See README.md.
  pause
  exit /b 1
)
findstr /b /c:"DATABASE_URL=postgresql" .env >nul 2>&1
if not errorlevel 1 (
  echo Starting the database...
  docker compose up -d --wait db
  if errorlevel 1 (
    echo The database did not start. Open Docker Desktop, wait until it is ready, then try again.
    pause
    exit /b 1
  )
)
".venv\Scripts\python.exe" manage.py migrate -v 0
if errorlevel 1 (
  echo The database could not be updated. See the message above.
  pause
  exit /b 1
)
if exist ".venv-ai\Scripts\python.exe" (
  echo Starting text recognition in a minimized window. Close that window to stop it.
  start "Text recognition" /min ".venv-ai\Scripts\python.exe" -m uvicorn ai_service.main:app --host 127.0.0.1 --port 8002 --log-level warning
)
echo Website: http://127.0.0.1:8001/
echo Keep this window open while testing. Press Ctrl+C to stop.
".venv\Scripts\python.exe" manage.py runserver 127.0.0.1:8001 --noreload --insecure
pause
