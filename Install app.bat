@echo off
rem Double-click once to put Naira FX on the desktop and in the Start menu.
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0open_app.ps1" -Install
echo.
pause
