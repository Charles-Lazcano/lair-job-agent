# Keeps The Lair up: every 15 seconds, if the app (port 8000) or the chat bridge (port 8766) is not listening,
# start-lair.ps1 brings it back. Started hidden by start-lair.ps1; stop-lair.ps1 stops it first.
# Waits 45s after a restart before checking again so a slow boot or a uvicorn --reload isn't counted as a crash.
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$log = Join-Path $dir 'data\watchdog.log'
function Test-Port($p) { [bool](Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue) }
while ($true) {
    Start-Sleep -Seconds 15
    $app = Test-Port 8000; $bridge = Test-Port 8766
    if ($app -and $bridge) { continue }
    Start-Sleep -Seconds 5   # a reload can drop the port for a moment: look again before acting
    $app = Test-Port 8000; $bridge = Test-Port 8766
    if ($app -and $bridge) { continue }
    $down = @(); if (-not $app) { $down += 'app' }; if (-not $bridge) { $down += 'bridge' }
    Add-Content -Path $log -Value "$(Get-Date -Format s) down: $($down -join ', '), restarting"
    & (Join-Path $dir 'start-lair.ps1') -NoWatchdog *>> $log
    Start-Sleep -Seconds 45
}
