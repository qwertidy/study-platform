@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Python virtual environment not found. See README.md.
  pause
  exit /b 1
)
findstr /b /c:"DATABASE_URL=postgresql" .env >nul 2>&1
if not errorlevel 1 (
  docker compose up -d --wait db
  if errorlevel 1 (
    echo The database did not start. Open Docker Desktop, wait until it is ready, then try again.
    pause
    exit /b 1
  )
)
".venv\Scripts\python.exe" tools\demo.py
pause
