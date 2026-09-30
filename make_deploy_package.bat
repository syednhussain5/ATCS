@echo off
rem Copies what the Vissim PC needs into a local folder (default C:\ATCS_Vissim): code, config, junction data,
rem OSM cache, docs - not _archive, old runs, .venv, .git, caches, logs or .env (the broker password stays on
rem each PC; setup_windows.bat creates .env there). Nothing at the target is deleted, so running it again over
rem an installed copy updates the code and keeps that PC's .env, .venv and runs (stop its worker first).
rem Usage:  make_deploy_package.bat [target folder]
setlocal EnableExtensions
set "SRC=%~dp0"
set "SRC=%SRC:~0,-1%"
set "DST=%~1"
if "%DST%"=="" set "DST=C:\ATCS_Vissim"
rem a folder in OneDrive (\OneDrive\ or \OneDrive - <organisation>\) or inside this project is refused
powershell -NoProfile -Command "$d = [IO.Path]::GetFullPath($env:DST).TrimEnd('\') + '\'; $s = [IO.Path]::GetFullPath($env:SRC) + '\'; if ($d -match '\\OneDrive( - [^\\]+)?\\') { exit 5 }; if ($d.StartsWith($s, 'OrdinalIgnoreCase')) { exit 6 }"
if %errorlevel% equ 5 (
  echo  "%DST%" is in OneDrive: choose a local folder such as C:\ATCS_Vissim
  exit /b 1
)
if %errorlevel% equ 6 (
  echo  "%DST%" is inside the project folder: choose a folder outside it such as C:\ATCS_Vissim
  exit /b 1
)

robocopy "%SRC%" "%DST%" /E /R:1 /W:1 /NFL /NDL /NJH /NP ^
  /XD "%SRC%\_archive" "%SRC%\vissim_models" "%SRC%\vissim_results" "%SRC%\.venv" "%SRC%\.git" "%SRC%\.claude" __pycache__ .idea .vscode ^
  /XF .env *.pyc *.log
if errorlevel 8 (
  echo  Copy failed - robocopy exit code %errorlevel%
  exit /b 1
)
echo.
echo  Package ready: %DST%
echo  On the Vissim PC: put the folder on a local disk, not OneDrive, then run setup_windows.bat in it.
exit /b 0
