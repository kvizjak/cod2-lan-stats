@echo off
setlocal
cd /d "%~dp0"
title Cerje LAN app

if exist ".venv\installed.txt" goto run

echo First start: installing. This needs internet once.
where py >nul 2>nul
if errorlevel 1 (set "PY=python") else (set "PY=py -3")
%PY% -c "import sys; sys.exit(sys.version_info < (3, 11))"
if errorlevel 1 (
  echo.
  echo Python 3.11 or newer was not found. Install 64-bit Python from https://www.python.org
  echo and select "Add python.exe to PATH" in the installer. Then start this file again.
  pause
  exit /b 1
)
%PY% -m venv .venv
if errorlevel 1 goto failed
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto failed
echo ok> ".venv\installed.txt"

:run
".venv\Scripts\python.exe" run.py
echo.
echo The app has stopped.
pause
exit /b 0

:failed
echo.
echo Installation failed. Check the internet connection and the messages above, then try again.
pause
exit /b 1
