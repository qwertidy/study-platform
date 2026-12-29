@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Python virtual environment not found. See README.md.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" tools\site_backup.py backup
pause
