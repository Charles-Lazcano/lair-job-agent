"""Which resume an application uses, and the file name the recruiter sees.

Policy (settings.yaml resume.mode):
  when_needed (default)  your base resume, unless Claude (Haiku, ~$0.0001) decides this job description needs a
                         tailored version; tailoring is always Jake's format and passes the no-fabrication check
                         and Codex (the sidekick) review
  base_only              always the base resume
  always                 tailor every application
Every upload is a copy named like "First_Last_Resume.pdf", never swe_resume.pdf or Company_Title.pdf.
The job's resume_used column records what was sent ("base" or the tailored PDF's file name).
"""
from __future__ import annotations

import re
import shutil
from pathlib import Path

from . import db
from .config import DATA, TAILORED, settings

BASE = "base"


def mode() -> str:
    return (settings().get("resume", {}) or {}).get("mode", "when_needed")


def upload_name() -> str:
    p = settings().get("profile", {})
    name = "_".join(x for x in (p.get("first_name"), p.get("last_name")) if x) or "Resume"
    return re.sub(r"[^A-Za-z0-9_]+", "_", name) + "_Resume.pdf"


def choose(job: dict) -> tuple[Path, str]:
    """(source PDF, label) for this job: the tailored PDF if one exists, else the base resume."""
    from .tailor import base_resume_path
    t = job.get("tailored_pdf")
    if t and (TAILORED / t).exists():
        return TAILORED / t, t
    return base_resume_path(job.get("kind") or "newgrad"), BASE


def upload_copy(job: dict) -> tuple[Path, str]:
    """Copy the chosen resume to data/uploads/<job>/<First_Last_Resume.pdf> and return (copy, label)."""
    src, label = choose(job)
    if not src.exists():
        raise FileNotFoundError(f"resume not found: {src}")
    d = DATA / "uploads" / re.sub(r"[^A-Za-z0-9_-]+", "_", job["id"])
    d.mkdir(parents=True, exist_ok=True)
    dst = d / upload_name()
    shutil.copyfile(src, dst)
    return dst, label


def record(job_id: str, label: str) -> None:
    db.update_job(job_id, resume_used=label)
