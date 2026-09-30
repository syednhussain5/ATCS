@echo off
setlocal EnableExtensions
title Nagpur ATCS - Vissim simulation worker (RabbitMQ)
cd /d "%~dp0"
set "PY=python"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"

echo ======================================================================
echo      NAGPUR ATCS - PTV VISSIM SIMULATION WORKER (RabbitMQ)
echo ======================================================================
echo  simulation_data             5-minute data  -^> vissim_simulation_response
echo  simulation_scenario         scenarios      -^> simulation_scenario_response
echo  simulation-forecast         forecasts      -^> forecast-response
echo  vissim_simulation_request   direct runs    -^> vissim_simulation_response
echo  Keep this window open; Vissim opens and closes for every run.
echo  (start_worker_background.bat runs it minimized with a log file)
echo ======================================================================
echo.

"%PY%" vissim_queue_worker.py --check
if errorlevel 1 (
  echo.
  echo  The check failed: fix the [ERROR] lines above - .env for the broker login and this PC's Vissim.
  pause
  exit /b 1
)
"%PY%" vissim_queue_worker.py
pause
