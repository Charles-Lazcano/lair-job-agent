# Starts The Lair as hidden background processes that keep running after you close the window or the terminal:
#   * the app (port 8000, auto-reloads on Python edits)   log: data\server.log
#   * the Claude Code chat bridge (port 8766)              log: data\bridge.log
#   * a watchdog that restarts either one if it crashes  log: data\watchdog.log
# They stop on a PC restart or when you run stop-lair.ps1.
param([switch]$NoWatchdog)
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$py = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'   # python.org installer default
if (-not (Test-Path $py)) { $py = (Get-Command python -ErrorAction SilentlyContinue).Source }
New-Item -ItemType Directory -Force (Join-Path $dir 'data') | Out-Null
$hidden = New-CimInstance -ClassName Win32_ProcessStartup -ClientOnly -Property @{ ShowWindow = [uint16]0 }

function Start-Hidden($argsLine, $log) {
    $cmd = "cmd.exe /c `"`"$py`" -u $argsLine >> `"$dir\data\$log`" 2>&1`""
    $r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = $cmd; CurrentDirectory = $dir; ProcessStartupInformation = $hidden }
    return $r.ProcessId
}

if (Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue) {
    Write-Host 'The Lair app is already running on port 8000.'
} else {
    $p = Start-Hidden '-m jobbot serve' 'server.log'
    Write-Host "started The Lair app (pid $p) -> http://localhost:8000"
}
if (Get-NetTCPConnection -LocalPort 8766 -State Listen -ErrorAction SilentlyContinue) {
    Write-Host 'The Claude chat bridge is already running on port 8766.'
} else {
    $p = Start-Hidden 'bridge\claude_bridge.py' 'bridge.log'
    Write-Host "started the Claude chat bridge (pid $p) -> localhost:8766"
}
if (-not $NoWatchdog) {
    $wd = Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" | Where-Object { $_.CommandLine -match 'lair-watchdog\.ps1' }
    if ($wd) { Write-Host 'The watchdog is already running.' } else {
        $cmd = "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$dir\lair-watchdog.ps1`""
        $r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = $cmd; CurrentDirectory = $dir; ProcessStartupInformation = $hidden }
        Write-Host "started the watchdog (pid $($r.ProcessId)): restarts the app or bridge if either crashes"
    }
}
