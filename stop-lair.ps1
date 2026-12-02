# Stops The Lair app (and its auto-reload worker), the Claude chat bridge, and the watchdog.
# the watchdog goes first, or it would start everything again
Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" | Where-Object { $_.CommandLine -match 'lair-watchdog\.ps1' } | ForEach-Object {
    Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue; Write-Host "stopped watchdog pid $($_.ProcessId)"
}
$procs = Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object {
    $_.CommandLine -match 'jobbot serve' -or $_.CommandLine -match 'claude_bridge\.py' -or
    ($_.CommandLine -match 'multiprocessing' -and $_.CommandLine -match 'jobbot')
}
# uvicorn's reload worker is "python -c from multiprocessing.spawn import spawn_main(parent_pid=N)": its command
# line has no "jobbot", and it keeps serving port 8000 even after its parent dies, so match it by parent pid too
$ids = @($procs | ForEach-Object { $_.ProcessId })
$listeners = @(Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue | ForEach-Object { $_.OwningProcess })
$workers = Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object {
    $_.CommandLine -match 'spawn_main' -and (($ids + $listeners) -contains $_.ParentProcessId -or
        ($_.CommandLine -match 'parent_pid=(\d+)' -and ($ids + $listeners) -contains [int]$Matches[1]))
}
$procs = @($procs) + @($workers) | Where-Object { $_ }
if (-not $procs) { Write-Host 'The Lair is not running.'; exit }
$procs | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue; Write-Host "stopped pid $($_.ProcessId)" }
# the uvicorn reload worker is a child without "jobbot" in its command line: stop anything still on port 8000
Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue | ForEach-Object {
    Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue; Write-Host "stopped pid $($_.OwningProcess) (port 8000)"
}
