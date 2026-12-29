@echo off
docker stop -t 30 study-platform-all
echo Stopped. Accounts and tasks are kept for the next start.
if not "%~1"=="/quiet" pause
