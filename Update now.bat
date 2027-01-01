@echo off
rem Double-click to load the latest rates and your inputs, then open the dashboard.
cd /d "%~dp0"
title NGN FX - updating
echo Updating rates and inputs. This takes about a minute.
echo.
"%~dp0venv\Scripts\python.exe" "%~dp0run_pipeline.py" daily --open
if errorlevel 1 (
  echo.
  echo The official rate did not load. The reason is in the lines above.
  pause
)
