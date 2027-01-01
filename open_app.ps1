# Opens the dashboard in its own window, without browser tabs or an address bar.
#   -Install  also adds "Naira FX" to the desktop and the Start menu
param([switch]$Install)
$page = Join-Path $PSScriptRoot 'reports\NGN FX Dashboard.html'
if (-not (Test-Path $page)) { Write-Host 'No dashboard yet. Double-click "Update now.bat" first.'; exit 1 }
$url  = ([uri]$page).AbsoluteUri
$edge = @("${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe", "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe",
          "$env:ProgramFiles\Google\Chrome\Application\chrome.exe", "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe") |
        Where-Object { Test-Path $_ } | Select-Object -First 1
if ($Install -and $edge) {
    $shell = New-Object -ComObject WScript.Shell
    foreach ($folder in [Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs')) {
        $s = $shell.CreateShortcut((Join-Path $folder 'Naira FX.lnk'))
        $s.TargetPath   = $edge
        $s.Arguments    = "--app=`"$url`""
        $s.IconLocation = (Join-Path $PSScriptRoot 'pipeline\naira-fx.ico')
        $s.Description  = 'Naira FX desk'
        $s.Save()
    }
    Write-Host 'Naira FX is now on your desktop and in the Start menu.'
}
if ($edge) { Start-Process $edge "--app=`"$url`" --window-size=1380,900" } else { Start-Process $page }
