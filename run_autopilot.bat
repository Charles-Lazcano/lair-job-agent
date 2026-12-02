@echo off
rem Starts The Lair app + Claude chat bridge in the background (no window). Use it for start-at-login:
rem   schtasks /create /tn "Lair Autopilot" /sc onlogon /rl limited /tr "\"%~dp0run_autopilot.bat\""
rem Remove with: schtasks /delete /tn "Lair Autopilot" /f
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "%~dp0start-lair.ps1"
