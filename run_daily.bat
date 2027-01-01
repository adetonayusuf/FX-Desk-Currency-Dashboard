@echo off
rem Called by the scheduled task 'NGN FX - CBN daily ingest'. See run_pipeline.py.
cd /d "%~dp0"
"%~dp0venv\Scripts\python.exe" "%~dp0run_pipeline.py" daily
exit /b %ERRORLEVEL%
