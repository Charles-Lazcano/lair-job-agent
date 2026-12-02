#!/usr/bin/env sh
# Starts The Lair app + Claude chat bridge in the background. For start-at-login on macOS, see README (launchd).
cd "$(dirname "$0")"
mkdir -p data
PY="${PYTHON:-python3}"
nc -z 127.0.0.1 8000 2>/dev/null || nohup "$PY" -u -m jobbot serve >> data/server.log 2>&1 &
nc -z 127.0.0.1 8766 2>/dev/null || nohup "$PY" -u bridge/claude_bridge.py >> data/bridge.log 2>&1 &
echo "The Lair: http://localhost:8000 (chat bridge on 8766)"
