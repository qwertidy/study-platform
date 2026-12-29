@echo off
setlocal
cd /d "%~dp0"
set NAME=study-platform-all
docker info >nul 2>&1
if errorlevel 1 (
  echo Docker is not running. Open Docker Desktop, wait until it is ready, then try again.
  pause
  exit /b 1
)
docker image inspect %NAME%:latest >nul 2>&1
if errorlevel 1 (
  echo First start: loading the image. This takes a few minutes.
  docker load -i "%NAME%.tar"
  if errorlevel 1 (
    pause
    exit /b 1
  )
)
docker ps --format "{{.Names}}" | findstr /x "%NAME%" >nul
if not errorlevel 1 goto ready
docker rm %NAME% >nul 2>&1
set RUN=docker run -d --name %NAME% -p 127.0.0.1:8001:8001 -v %NAME%-data:/data
%RUN% --gpus all %NAME%:latest >nul 2>&1
if not errorlevel 1 goto ready
rem No usable NVIDIA card: the processor does the work, only slower.
docker rm -f %NAME% >nul 2>&1
echo Starting without a graphics card.
%RUN% %NAME%:latest
if errorlevel 1 (
  echo Could not start. Port 8001 may be in use by another program.
  docker rm %NAME% >nul 2>&1
  pause
  exit /b 1
)
:ready
echo Waiting for the website...
for /l %%i in (1,1,90) do (
  curl -s -f -o nul http://127.0.0.1:8001/health/ && goto open
  ping -n 3 127.0.0.1 >nul
)
echo The website did not answer. Details:
docker logs --tail 30 %NAME%
pause
exit /b 1
:open
echo Ready: http://127.0.0.1:8001/
if not "%~1"=="/quiet" start "" http://127.0.0.1:8001/
