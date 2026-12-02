"""Paths, env vars and settings.yaml loading."""
from __future__ import annotations

import os
from pathlib import Path

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

DATA = ROOT / "data"
DB_PATH = DATA / "jobbot.db"
BROWSER_PROFILE = DATA / "browser-profile"
RESUMES = ROOT / "resumes"
BASE_RESUMES = RESUMES / "base"
TAILORED = RESUMES / "tailored"
STATIC = ROOT / "static"
TEMPLATES = ROOT / "templates"
SETTINGS_PATH = ROOT / "settings.yaml"

for p in (DATA, BASE_RESUMES, TAILORED):
    p.mkdir(parents=True, exist_ok=True)

# settings.yaml holds your personal profile and is gitignored; the first run starts it from the example.
if not SETTINGS_PATH.exists() and (ROOT / "settings.example.yaml").exists():
    SETTINGS_PATH.write_bytes((ROOT / "settings.example.yaml").read_bytes())

STATUSES = ["new", "saved", "tailored", "applied", "interviewing", "offer", "rejected", "skipped"]


def settings() -> dict:
    """Re-read settings.yaml every call so edits apply live."""
    with open(SETTINGS_PATH, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def env(name: str, default: str | None = None) -> str | None:
    v = os.environ.get(name, default)
    return v if v else default


def model() -> str:
    return env("JOBBOT_MODEL", "claude-sonnet-5-5")
