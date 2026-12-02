#!/usr/bin/env sh
cd "$(dirname "$0")"
[ -f .env ] || cp .env.example .env
( sleep 2; (xdg-open http://localhost:8000 || open http://localhost:8000) >/dev/null 2>&1 ) &
exec python3 -m jobbot serve
