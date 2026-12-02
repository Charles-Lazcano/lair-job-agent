# Desktop launcher for The Lair: opens the app window on the loading screen right away, starts the
# server (hidden) if it isn't already running, and the loading screen switches to the cave once the
# server answers. Closing the window does NOT stop the server; run stop-lair.ps1 for that.
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$loading = ([System.Uri](Join-Path $dir 'loading.html')).AbsoluteUri

$edge = 'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe'
$chrome = 'C:\Program Files\Google\Chrome\Application\chrome.exe'
if (Test-Path $edge) { Start-Process $edge "--app=$loading --window-size=1440,900" }
elseif (Test-Path $chrome) { Start-Process $chrome "--app=$loading --window-size=1440,900" }
else { Start-Process $loading }

# start-lair.ps1 starts the app and the chat bridge if they are not already running
& (Join-Path $dir 'start-lair.ps1') | Out-Null
