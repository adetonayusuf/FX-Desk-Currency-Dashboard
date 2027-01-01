# =====================================================================
# NGN FX Pipeline - one-time setup on Windows
#
# Run from PowerShell in this folder:
#   powershell -ExecutionPolicy Bypass -File .\setup.ps1
#
# First run : creates the virtual environment, installs packages, creates
#             .env and opens it in Notepad for your PostgreSQL password.
# Second run: creates the ngn_fx database, applies the schema, checks the
#             CBN responds and loads the full rate history.
# Safe to run again at any time.
# =====================================================================

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

function Find-Python {
    $candidates = @(
        @{ exe = "python"; args = @() },
        @{ exe = "py";     args = @("-3") },
        @{ exe = (Join-Path $env:USERPROFILE "anaconda3\python.exe"); args = @() }
    )
    foreach ($c in $candidates) {
        try {
            $out = & $c.exe @($c.args + @("-c", "import sys; print(sys.version_info >= (3, 9))")) 2>$null
            if ($LASTEXITCODE -eq 0 -and $out -match "True") { return $c }
        } catch { }
    }
    throw "Python 3.9+ not found. Install Python from python.org (tick 'Add to PATH') and run again."
}

Write-Host ""
Write-Host "[1/6] Virtual environment" -ForegroundColor Cyan
if (-not (Test-Path ".\venv\Scripts\python.exe")) {
    $base = Find-Python
    Write-Host "      Using $($base.exe) $($base.args -join ' ')"
    & $base.exe @($base.args + @("-m", "venv", "venv"))
    if ($LASTEXITCODE -ne 0) { throw "Could not create the virtual environment." }
} else {
    Write-Host "      Already exists"
}
$py = Join-Path $PSScriptRoot "venv\Scripts\python.exe"

Write-Host "[2/6] Installing packages" -ForegroundColor Cyan
& $py -m pip install --quiet --upgrade pip
& $py -m pip install --quiet -r requirements.txt
if ($LASTEXITCODE -ne 0) { throw "pip install failed." }

Write-Host "[3/6] Configuration (.env)" -ForegroundColor Cyan
if (-not (Test-Path ".\.env")) {
    Copy-Item ".env.example" ".env"
    Write-Host ""
    Write-Host "      .env created and opened in Notepad." -ForegroundColor Yellow
    Write-Host "      Replace YOUR_PASSWORD with your PostgreSQL password, save, close Notepad," -ForegroundColor Yellow
    Write-Host "      then run this script again." -ForegroundColor Yellow
    Start-Process notepad.exe ".env" -Wait
    exit 0
}
if ((Get-Content ".env" -Raw) -match "YOUR_PASSWORD") {
    Write-Host "      .env still contains YOUR_PASSWORD. Edit it, then run this script again." -ForegroundColor Yellow
    Start-Process notepad.exe ".env" -Wait
    exit 0
}
Write-Host "      OK"

Write-Host "[4/6] Database" -ForegroundColor Cyan
& $py "ingest\create_database.py"
if ($LASTEXITCODE -ne 0) { throw "Database step failed (see message above)." }

Write-Host "[5/6] Schema" -ForegroundColor Cyan
& $py "ingest\cbn_ingest.py" --init-db
if ($LASTEXITCODE -ne 0) { throw "Applying the schema failed." }

Write-Host "[6/6] CBN connection test, then full history load" -ForegroundColor Cyan
& $py "ingest\cbn_ingest.py" --dry-run
if ($LASTEXITCODE -ne 0) {
    throw "Could not read data from the CBN. Check your internet connection and try again."
}
& $py "ingest\cbn_ingest.py" --mode backfill
$code = $LASTEXITCODE
& $py "ingest\load_inputs.py" --create
& $py "run_pipeline.py" street

Write-Host ""
if ($code -eq 0) {
    Write-Host "Setup complete. History is loaded into the ngn_fx database." -ForegroundColor Green
    Write-Host "Next: run .\schedule_task.ps1 to schedule the daily updates."
} else {
    Write-Host "History load finished with errors (exit code $code). Read the messages above." -ForegroundColor Red
}
exit $code
