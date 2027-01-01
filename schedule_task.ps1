# =====================================================================
# NGN FX Pipeline - schedule the runs in Windows Task Scheduler
#
# Run from PowerShell in this folder:
#   powershell -ExecutionPolicy Bypass -File .\schedule_task.ps1
#
# Creates (or replaces) two tasks:
#
#   "NGN FX - CBN daily ingest"   (run_daily.bat: everything)
#       18:15 Mon-Fri  - catch the day's CBN close
#       08:00 Tue-Sat  - catch late publication before the working day
#
#   "NGN FX - parallel rates"     (run_parallel.bat: street rates)
#       10:30 and 14:30 every day, weekends included - the street market
#       trades every day and the trackers update hourly
#
# If the computer was off or asleep at a scheduled time, the run starts as
# soon as it is back on. The tasks run while you are signed in.
# =====================================================================

$ErrorActionPreference = "Stop"
$root = $PSScriptRoot

if (-not (Test-Path (Join-Path $root "venv\Scripts\python.exe"))) {
    throw "Run setup.ps1 first (the virtual environment is missing)."
}

$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 60) `
    -MultipleInstances IgnoreNew

# --- 1. Daily CBN task ------------------------------------------------
$dailyName = "NGN FX - CBN daily ingest"
$dailyBat  = Join-Path $root "run_daily.bat"
$dailyAction = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$dailyBat`"" -WorkingDirectory $root
$evening = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday, Tuesday, Wednesday, Thursday, Friday -At "18:15"
$morning = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Tuesday, Wednesday, Thursday, Friday, Saturday -At "08:00"

Register-ScheduledTask `
    -TaskName $dailyName `
    -Action $dailyAction `
    -Trigger @($evening, $morning) `
    -Settings $settings `
    -Description "Loads all NGN FX rates and inputs, raises alerts and rebuilds the dashboard." `
    -Force | Out-Null
Write-Host "Scheduled task '$dailyName' created." -ForegroundColor Green

# --- 2. Parallel market task -------------------------------------------
$parName = "NGN FX - parallel rates"
$parBat  = Join-Path $root "run_parallel.bat"
$parAction = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$parBat`"" -WorkingDirectory $root
$late_morning = New-ScheduledTaskTrigger -Daily -At "10:30"
$afternoon    = New-ScheduledTaskTrigger -Daily -At "14:30"

Register-ScheduledTask `
    -TaskName $parName `
    -Action $parAction `
    -Trigger @($late_morning, $afternoon) `
    -Settings $settings `
    -Description "Collects street naira rates and rebuilds the dashboard." `
    -Force | Out-Null
Write-Host "Scheduled task '$parName' created." -ForegroundColor Green

Write-Host ""
Write-Host "Test them now with:"
Write-Host "  Start-ScheduledTask -TaskName '$dailyName'"
Write-Host "  Start-ScheduledTask -TaskName '$parName'"
Write-Host "Logs are written to: $(Join-Path $root 'logs')"
