@echo off
rem Called by the scheduled task 'NGN FX - parallel rates'. See run_pipeline.py.
cd /d "%~dp0"
"%~dp0venv\Scripts\python.exe" "%~dp0run_pipeline.py" street
exit /b %ERRORLEVEL%
