@echo off
rem Starts the Vissim queue worker minimized, restarting it if it stops. Log: vissim_models\_queue\worker.log
rem (rolled over at 20 MB to worker.log.1 .. .5). Starting it again while a worker runs does nothing.
rem Needs a logged-in Windows session (Vissim opens a window per run). Uses .venv (setup_windows.bat) if present.
rem Stop it: close the minimized "ATCS Vissim worker" window (or end its python.exe).
setlocal EnableExtensions
cd /d "%~dp0"
set "PY=python"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
set "LOGDIR=vissim_models\_queue"
if not exist "%LOGDIR%" mkdir "%LOGDIR%"
if /i "%~1"=="--loop" goto loop
start "ATCS Vissim worker" /min cmd /c ""%~f0" --loop"
exit /b 0

:loop
rem the Python of .venv as soon as setup_windows.bat has made it (also for a loop started before the setup)
set "PY=python"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
rem The worker writes worker.log itself, and only it may hold that file open (cmd cannot append to a file another
rem process writes). Errors from before its log is open (a crash at start) go to a file of this start, added to the
rem log once the worker has stopped. Exit code 3 = another worker is already running: this copy stops.
del /q "%LOGDIR%\start_*.tmp" 2>nul
set "ERR=%LOGDIR%\start_%RANDOM%%RANDOM%.tmp"
"%PY%" -u vissim_queue_worker.py --log 2> "%ERR%"
set "RC=%errorlevel%"
if "%RC%"=="3" (
  del "%ERR%" 2>nul
  exit /b 3
)
>> "%LOGDIR%\worker.log" (
  type "%ERR%" 2>nul
  echo [%date% %time%] worker stopped - exit code %RC% - restarting in 30 s
)
del "%ERR%" 2>nul
timeout /t 30 /nobreak >nul
goto loop
