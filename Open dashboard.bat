@echo off
rem Double-click to open the app with the rates it last loaded.
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0open_app.ps1"
if errorlevel 1 pause
