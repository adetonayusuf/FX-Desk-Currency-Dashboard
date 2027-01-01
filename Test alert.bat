@echo off
rem Double-click to send a test alert to every channel that is set up.
cd /d "%~dp0"
title NGN FX - test alert
echo Sending a test alert...
echo.
"%~dp0venv\Scripts\python.exe" "%~dp0pipeline\notify.py" --test
echo.
echo Windows: look at the bottom right of the screen.
echo To get alerts on your phone, see "Alerts on your phone" in docs\SETUP.md.
echo.
pause
