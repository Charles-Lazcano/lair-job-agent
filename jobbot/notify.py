"""Desktop notification (Windows toast via PowerShell; falls back to a log line elsewhere)."""
from __future__ import annotations

import logging
import subprocess
import sys

log = logging.getLogger("jobbot.notify")

PS = r"""
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
$t = [Security.SecurityElement]::Escape($env:JB_TITLE); $b = [Security.SecurityElement]::Escape($env:JB_BODY)
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml("<toast><visual><binding template='ToastGeneric'><text>$t</text><text>$b</text></binding></visual></toast>")
$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($xml))
"""


def notify(title: str, body: str) -> None:
    log.warning("NOTIFY %s: %s", title, body)
    if sys.platform != "win32":
        return
    try:
        import os
        env = {**os.environ, "JB_TITLE": title[:120], "JB_BODY": body[:300]}
        subprocess.Popen(["powershell.exe", "-NoProfile", "-WindowStyle", "Hidden", "-Command", PS], env=env,
                         creationflags=0x08000000)  # CREATE_NO_WINDOW
    except Exception:
        log.exception("toast failed")
