"""Build the base resume (resumes/base/swe_resume.pdf + .tex) from resumes/base/master.yaml in Jake's format.

    python -m jobbot build-resume [--out DIR]

The PDF it writes is the source of truth tailoring is checked against, so master.yaml is where your real
experience lives. Contact and education come from settings.yaml profile.
"""
from __future__ import annotations

import shutil
from pathlib import Path

import yaml

from . import browser
from .config import BASE_RESUMES, settings
from .tailor import Tailored, render_html, render_tex, render_text

MASTER = BASE_RESUMES / "master.yaml"
MARGIN = {"top": "0.5in", "bottom": "0.5in", "left": "0.5in", "right": "0.5in"}


def load() -> Tailored:
    data = yaml.safe_load(MASTER.read_text(encoding="utf-8")) or {}
    return Tailored.model_validate({**data, "gaps": []})


async def build(out_dir: Path | None = None) -> dict:
    from pypdf import PdfReader
    t, profile = load(), settings().get("profile", {})
    pdf = BASE_RESUMES / "swe_resume.pdf"
    page = render_html(t, profile)
    pages, used = 0, 1.0
    for scale in (1.0, 0.97, 0.94, 0.91, 0.88):
        await browser.html_to_pdf(page, str(pdf), scale, MARGIN)
        pages, used = len(PdfReader(str(pdf)).pages), scale
        if pages <= 1:
            break
    pdf.with_suffix(".tex").write_text(render_tex(t, profile), encoding="utf-8")
    copies = []
    if out_dir:
        name = f"{profile.get('first_name', 'Resume')}_{profile.get('last_name', '')}_Resume".strip("_")
        for src, ext in ((pdf, ".pdf"), (pdf.with_suffix(".tex"), ".tex")):
            dst = Path(out_dir) / f"{name}{ext}"
            shutil.copyfile(src, dst)
            copies.append(str(dst))
    text = "\n".join((p.extract_text() or "") for p in PdfReader(str(pdf)).pages)
    return {"pdf": str(pdf), "pages": pages, "scale": used, "copies": copies, "extracted_chars": len(text),
            "text": render_text(t, profile)}
