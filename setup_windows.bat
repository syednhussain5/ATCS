@echo off
rem One-time setup of the Vissim PC, in the project folder: Python packages in .venv, .env (broker login), check.
rem Needs Python 3.10+ (python.org) and PTV Vissim installed, licensed and opened once by this Windows user.
rem Run it again after changing .env or installing Vissim: it only redoes what is missing, then checks.
setlocal EnableExtensions
title Nagpur ATCS - Vissim worker setup
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo Creating the Python environment .venv ...
  py -3 -m venv .venv 2>nul || python -m venv .venv
)
if not exist ".venv\Scripts\python.exe" (
  echo.
  echo  Python not found: install Python 3.10 or newer from https://www.python.org/downloads/windows/
  echo  - tick "Add python.exe to PATH" - then run setup_windows.bat again.
  pause
  exit /b 1
)

echo Installing the Python packages ...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt
if errorlevel 1 (
  echo.
  echo  pip could not install requirements.txt: this PC needs internet access for it, or download the
  echo  pika .whl file from pypi.org/project/pika on another PC, copy it here and run:
  echo      .venv\Scripts\python.exe -m pip install [that .whl file]
  pause
  exit /b 1
)

if not exist ".env" (
  copy /y ".env.example" ".env" >nul
  echo.
  echo  Created .env from .env.example. Notepad opens it: set RABBITMQ_PASS - and VISSIM_LICENSE=full
  echo  on a PC with a full Vissim licence - then save, close Notepad and the setup continues.
  notepad ".env"
)

echo.
".venv\Scripts\python.exe" vissim_queue_worker.py --check
if errorlevel 1 (
  echo.
  echo  Fix the [ERROR] lines above, then run setup_windows.bat again.
  pause
  exit /b 1
)
echo.
echo  Setup OK. Start the worker with start_worker_background.bat - at every logon: install_autostart.bat
pause
