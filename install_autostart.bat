@echo off
rem Makes the Vissim queue worker start (minimized) every time this user logs on to Windows,
rem via a shortcut in the user's Startup folder. Run it once; remove it with:  install_autostart.bat --remove
setlocal EnableExtensions
set "LNK=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\ATCS Vissim worker.lnk"
if /i "%~1"=="--remove" (
  del "%LNK%" 2>nul && echo Autostart removed. || echo No autostart shortcut found.
  exit /b 0
)
powershell -NoProfile -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:LNK); $s.TargetPath='%~dp0start_worker_background.bat'; $s.WorkingDirectory='%~dp0'; $s.WindowStyle=7; $s.Save()"
if exist "%LNK%" (echo Autostart installed: the worker starts minimized at every logon.) else (echo Could not create "%LNK%")
