"""Single-user local login: scrypt password hash + HMAC-signed session cookie, both kept in .env."""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import time

from .config import ROOT

ENV = ROOT / ".env"
COOKIE = "lair_session"
SESSION_DAYS = 14


def _env_set(key: str, value: str) -> None:
    lines = ENV.read_text(encoding="utf-8").splitlines() if ENV.exists() else []
    out, done = [], False
    for ln in lines:
        if ln.split("=", 1)[0].strip() == key:
            out.append(f"{key}={value}")
            done = True
        else:
            out.append(ln)
    if not done:
        out.append(f"{key}={value}")
    ENV.write_text("\n".join(out) + "\n", encoding="utf-8")
    os.environ[key] = value


def _secret() -> bytes:
    s = os.environ.get("JOBBOT_SECRET")
    if not s:
        s = secrets.token_hex(32)
        _env_set("JOBBOT_SECRET", s)
    return s.encode()


def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${h.hex()}"


def has_password() -> bool:
    return bool(os.environ.get("JOBBOT_PASSWORD_HASH"))


def set_password(pw: str) -> None:
    if len(pw) < 8:
        raise ValueError("Use at least 8 characters.")
    _env_set("JOBBOT_PASSWORD_HASH", hash_password(pw))


def check_password(pw: str) -> bool:
    stored = os.environ.get("JOBBOT_PASSWORD_HASH", "")
    try:
        _, salt, h = stored.split("$")
    except ValueError:
        return False
    got = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1, dklen=32)
    return hmac.compare_digest(got.hex(), h)


def make_session() -> str:
    exp = str(int(time.time()) + SESSION_DAYS * 86400)
    sig = hmac.new(_secret(), exp.encode(), hashlib.sha256).hexdigest()
    return f"{exp}.{sig}"


def valid_session(token: str | None) -> bool:
    if not token or "." not in token:
        return False
    exp, sig = token.split(".", 1)
    good = hmac.new(_secret(), exp.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, good) and exp.isdigit() and int(exp) > time.time()
