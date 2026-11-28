@echo off
rem Installs Eclipse SUMO 1.24 (simulator + netconvert + TraCI) for the sumo_sim package and checks it runs.
rem Uses the project's .venv (made by setup_windows.bat) when it exists, else the Python on PATH.
rem Offline PC: copy the eclipse_sumo / traci / sumolib .whl files (pypi.org) next to this file first.
setlocal EnableExtensions
cd /d "%~dp0\.."
set "PY=python"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
echo Using %PY%
if exist "sumo_sim\eclipse_sumo-*.whl" (
  %PY% -m pip install --disable-pip-version-check --no-index --find-links sumo_sim -r sumo_sim\requirements.txt || goto :fail
) else (
  %PY% -m pip install --disable-pip-version-check -r sumo_sim\requirements.txt || goto :fail
)
%PY% -c "from sumo_sim.common import sumo_binary; import subprocess; print(subprocess.run([sumo_binary('sumo'), '--version'], capture_output=True, text=True).stdout.splitlines()[0])" || goto :fail
echo.
echo SUMO ready. Test run:
echo   %PY% -m sumo_sim.run rafi.json lcs.json rajrani.json gpo.json ahinsa.json --open
exit /b 0
:fail
echo SUMO setup failed.
exit /b 1
