"""SQLite storage. Re-ingesting never touches status, notes, applied_at or tailoring output."""
from __future__ import annotations

import json
import re
import sqlite3
import time
from contextlib import contextmanager

from .config import DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    source TEXT, company TEXT, title TEXT, location TEXT, url TEXT,
    category TEXT, kind TEXT, salary TEXT,
    posted_at INTEGER, first_seen INTEGER, applied_at INTEGER,
    status TEXT DEFAULT 'new', notes TEXT DEFAULT '',
    description TEXT, tailored_pdf TEXT, gaps TEXT DEFAULT '[]',
    tailored_json TEXT,
    fit INTEGER, fit_reason TEXT, auto_state TEXT
);
CREATE TABLE IF NOT EXISTS people (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT, company TEXT, name TEXT, headline TEXT, role_type TEXT,
    url TEXT, draft TEXT, contacted INTEGER DEFAULT 0,
    UNIQUE(job_id, url)
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT, at INTEGER, what TEXT
);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS autopilot_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at INTEGER, kind TEXT, job_id TEXT, what TEXT, target TEXT, screenshot TEXT, ok INTEGER DEFAULT 1, dry_run INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS needs_me (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at INTEGER, job_id TEXT, kind TEXT, title TEXT, detail TEXT, questions TEXT DEFAULT '[]',
    resolved INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS submissions (
    key TEXT PRIMARY KEY, job_id TEXT, at INTEGER, screenshot TEXT, dry_run INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS email_contacts (
    email TEXT PRIMARY KEY, person_id INTEGER, job_id TEXT, name TEXT, source TEXT,
    sent_at INTEGER, thread_id TEXT, message_id TEXT, replied INTEGER DEFAULT 0, opted_out INTEGER DEFAULT 0,
    last_checked INTEGER
);
CREATE TABLE IF NOT EXISTS llm_usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at INTEGER, feature TEXT, model TEXT, input_tokens INTEGER, output_tokens INTEGER,
    cache_write_tokens INTEGER, cache_read_tokens INTEGER, batch INTEGER DEFAULT 0, cost_usd REAL, job_id TEXT
);
CREATE TABLE IF NOT EXISTS reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at INTEGER, job_id TEXT, target TEXT, ref TEXT, round INTEGER DEFAULT 1,
    verdict TEXT, score INTEGER, summary TEXT, issues TEXT DEFAULT '[]', ms INTEGER
);
CREATE INDEX IF NOT EXISTS ix_reviews_job ON reviews(job_id);
CREATE TABLE IF NOT EXISTS removed_jobs (id TEXT PRIMARY KEY, posting_key TEXT, company TEXT, title TEXT, at INTEGER);
CREATE INDEX IF NOT EXISTS ix_removed_pk ON removed_jobs(posting_key);
CREATE INDEX IF NOT EXISTS ix_usage_at ON llm_usage(at);
CREATE INDEX IF NOT EXISTS ix_events_job ON events(job_id);
CREATE INDEX IF NOT EXISTS ix_log_at ON autopilot_log(at);
CREATE INDEX IF NOT EXISTS ix_people_job ON people(job_id);
"""

LIGHT_COLS = ("id, source, company, title, location, url, category, kind, salary, posted_at, "
              "first_seen, applied_at, status, notes, tailored_pdf, gaps, fit, fit_reason, auto_state, resume_used")
MIGRATIONS = ["ALTER TABLE jobs ADD COLUMN fit INTEGER", "ALTER TABLE jobs ADD COLUMN fit_reason TEXT",
              "ALTER TABLE jobs ADD COLUMN auto_state TEXT", "ALTER TABLE people ADD COLUMN email TEXT",
              "ALTER TABLE jobs ADD COLUMN resume_used TEXT",
              "ALTER TABLE needs_me ADD COLUMN suggestions TEXT",
              "ALTER TABLE jobs ADD COLUMN posting_key TEXT", "CREATE INDEX IF NOT EXISTS ix_jobs_pkey ON jobs(posting_key)"]


def connect() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    return con


@contextmanager
def conn():
    con = connect()
    try:
        yield con
        con.commit()
    finally:
        con.close()


def init() -> None:
    with conn() as c:
        c.executescript(SCHEMA)
        for m in MIGRATIONS:
            try:
                c.execute(m)
            except sqlite3.OperationalError:
                pass  # column already exists
        # one-time backfill: salary from descriptions already fetched
        if c.execute("SELECT v FROM kv WHERE k='pay_backfill'").fetchone() is None:
            from .pay import extract
            for jid, desc in c.execute("SELECT id, description FROM jobs WHERE (salary IS NULL OR salary='') "
                                       "AND description IS NOT NULL").fetchall():
                p = extract(desc)
                if p:
                    c.execute("UPDATE jobs SET salary=? WHERE id=?", (p, jid))
            c.execute("INSERT OR REPLACE INTO kv (k, v) VALUES ('pay_backfill', '1')")


def log(kind: str, what: str, job_id: str | None = None, target: str | None = None,
        screenshot: str | None = None, ok: bool = True, dry_run: bool = False) -> None:
    with conn() as c:
        c.execute("INSERT INTO autopilot_log (at, kind, job_id, what, target, screenshot, ok, dry_run) "
                  "VALUES (?,?,?,?,?,?,?,?)", (int(time.time()), kind, job_id, what, target, screenshot,
                                               1 if ok else 0, 1 if dry_run else 0))


def rows(sql: str, args: tuple = ()) -> list[dict]:
    with conn() as c:
        return [dict(r) for r in c.execute(sql, args)]


def execute(sql: str, args: tuple = ()) -> int:
    with conn() as c:
        cur = c.execute(sql, args)
        return cur.lastrowid


def add_needs(job_id: str | None, kind: str, title: str, detail: str = "", questions: list | None = None) -> None:
    # one open item per job+kind; refresh it instead of piling up duplicates
    with conn() as c:
        row = c.execute("SELECT id FROM needs_me WHERE job_id IS ? AND kind=? AND resolved=0", (job_id, kind)).fetchone()
        q = json.dumps(questions or [])
        if row:
            c.execute("UPDATE needs_me SET at=?, title=?, detail=?, questions=? WHERE id=?",
                      (int(time.time()), title, detail, q, row[0]))
        else:
            c.execute("INSERT INTO needs_me (at, job_id, kind, title, detail, questions) VALUES (?,?,?,?,?,?)",
                      (int(time.time()), job_id, kind, title, detail, q))


def _job(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    d = dict(row)
    try:
        d["gaps"] = json.loads(d.get("gaps") or "[]")
    except (TypeError, ValueError):
        d["gaps"] = []
    d.pop("tailored_json", None)
    return d


def posting_key(u: str) -> str:
    """The job site's own ID for a posting, so the same job is recognized however its link is written:
    'ashby:571ff25a-...' for jobs.ashbyhq.com/webAI/571ff25a-.../application?embed=true and .../webai/571ff25a-...
    Falls back to the normalized link."""
    from urllib.parse import parse_qs, urlsplit
    s = urlsplit((u or "").strip())
    host, path = s.netloc.lower(), s.path
    uuid = re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", path, re.I)
    if "ashbyhq.com" in host and uuid:
        return "ashby:" + uuid.group(0).lower()
    if "lever.co" in host and uuid:
        return "lever:" + uuid.group(0).lower()
    gh = parse_qs(s.query).get("gh_jid") or re.findall(r"/jobs/(\d{5,})", path)
    if gh and ("greenhouse.io" in host or "gh_jid" in s.query):
        return "greenhouse:" + gh[0]
    return norm_url(u).lower()


def norm_url(u: str) -> str:
    """Posting link without tracking params (Simplify adds ?utm_source=Simplify&ref=Simplify)."""
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
    s = urlsplit((u or "").strip())
    q = [(k, v) for k, v in parse_qsl(s.query, keep_blank_values=True) if not (k.startswith("utm_") or k in ("ref", "source", "src"))]
    return urlunsplit((s.scheme, s.netloc.lower(), s.path.rstrip("/"), urlencode(q), ""))


def upsert_jobs(jobs: list[dict]) -> int:
    """Insert new jobs; refresh listing fields on existing ones. Returns count of new ids."""
    now = int(time.time())
    new = 0
    with conn() as c:
        for j in jobs:
            j = {**j, "url": norm_url(j["url"])}
            pk = posting_key(j["url"])
            if c.execute("SELECT 1 FROM removed_jobs WHERE id=? OR posting_key=?", (j["id"], pk)).fetchone():
                continue   # you removed this job: never bring it back
            exists = c.execute("SELECT 1 FROM jobs WHERE id=?", (j["id"],)).fetchone()
            if exists:
                c.execute(
                    "UPDATE jobs SET company=?, title=?, location=?, url=?, category=?, kind=?, "
                    "salary=COALESCE(?, salary), posted_at=COALESCE(?, posted_at) WHERE id=?",
                    (j["company"], j["title"], j["location"], j["url"], j.get("category"),
                     j["kind"], j.get("salary"), j.get("posted_at"), j["id"]),
                )
            else:
                # the same posting is often on several lists: skip it if another source already has this link,
                # or the same company + title (case-insensitive)
                if c.execute("SELECT 1 FROM jobs WHERE posting_key=? OR (url=? OR url LIKE ?) OR (lower(company)=lower(?) AND lower(title)=lower(?) AND source<>?) LIMIT 1",
                             (pk, j["url"], j["url"] + "?%", j["company"], j["title"], j["source"])).fetchone():
                    continue
                c.execute(
                    "INSERT INTO jobs (id, source, company, title, location, url, category, kind, "
                    "salary, posted_at, first_seen, status, posting_key) VALUES (?,?,?,?,?,?,?,?,?,?,?,'new',?)",
                    (j["id"], j["source"], j["company"], j["title"], j["location"], j["url"],
                     j.get("category"), j["kind"], j.get("salary"), j.get("posted_at"), now, pk),
                )
                c.execute("INSERT INTO events (job_id, at, what) VALUES (?,?,?)",
                          (j["id"], now, f"found on {j['source']}"))
                new += 1
    return new


def remove_job(job_id: str) -> bool:
    """Delete a job and everything tied to it, and remember it so a later ingest never re-adds it.
    Real submissions are kept (they stop the bot from applying to the same posting twice)."""
    with conn() as c:
        row = c.execute("SELECT id, posting_key, company, title FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not row:
            return False
        c.execute("INSERT OR REPLACE INTO removed_jobs (id, posting_key, company, title, at) VALUES (?,?,?,?,?)",
                  (row["id"], row["posting_key"], row["company"], row["title"], int(time.time())))
        for t in ("events", "needs_me", "people", "reviews"):
            c.execute(f"DELETE FROM {t} WHERE job_id=?", (job_id,))
        c.execute("DELETE FROM submissions WHERE job_id=? AND dry_run=1", (job_id,))
        c.execute("DELETE FROM jobs WHERE id=?", (job_id,))
    return True


def list_jobs() -> list[dict]:
    with conn() as c:
        rows = c.execute(f"SELECT {LIGHT_COLS} FROM jobs ORDER BY COALESCE(posted_at, first_seen) DESC").fetchall()
    return [_job(r) for r in rows]


def get_job(job_id: str, full: bool = True) -> dict | None:
    with conn() as c:
        row = c.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row is None:
            return None
        job = _job(row)
        if full:
            job["people"] = [dict(r) for r in c.execute(
                "SELECT * FROM people WHERE job_id=? ORDER BY role_type, id", (job_id,))]
            job["events"] = [dict(r) for r in c.execute(
                "SELECT at, what FROM events WHERE job_id=? ORDER BY at DESC, id DESC", (job_id,))]
    if full:
        from .codex_review import latest
        job["reviews"] = latest(job_id)
    return job


def get_tailored_json(job_id: str) -> dict | None:
    with conn() as c:
        row = c.execute("SELECT tailored_json FROM jobs WHERE id=?", (job_id,)).fetchone()
    return json.loads(row[0]) if row and row[0] else None


def update_job(job_id: str, **fields) -> None:
    if not fields:
        return
    if "gaps" in fields and not isinstance(fields["gaps"], str):
        fields["gaps"] = json.dumps(fields["gaps"])
    if "tailored_json" in fields and not isinstance(fields["tailored_json"], str):
        fields["tailored_json"] = json.dumps(fields["tailored_json"])
    cols = ", ".join(f"{k}=?" for k in fields)
    pay = None
    if fields.get("description") and "salary" not in fields:
        from .pay import extract
        pay = extract(fields["description"])
    with conn() as c:
        c.execute(f"UPDATE jobs SET {cols} WHERE id=?", (*fields.values(), job_id))
        if pay:   # fill salary from the description only when the listing didn't give one
            c.execute("UPDATE jobs SET salary=? WHERE id=? AND (salary IS NULL OR salary='')", (pay, job_id))


def add_event(job_id: str, what: str) -> None:
    with conn() as c:
        c.execute("INSERT INTO events (job_id, at, what) VALUES (?,?,?)", (job_id, int(time.time()), what))


def replace_people(job_id: str, people: list[dict]) -> None:
    """Add newly found people; keep existing rows (and their contacted flag)."""
    with conn() as c:
        for p in people:
            c.execute(
                "INSERT INTO people (job_id, company, name, headline, role_type, url, draft) "
                "VALUES (?,?,?,?,?,?,?) ON CONFLICT(job_id, url) DO UPDATE SET "
                "draft=COALESCE(excluded.draft, people.draft), headline=excluded.headline",
                (job_id, p["company"], p["name"], p["headline"], p["role_type"], p["url"], p.get("draft")),
            )


def update_person(pid: int, **fields) -> dict | None:
    with conn() as c:
        if fields:
            cols = ", ".join(f"{k}=?" for k in fields)
            c.execute(f"UPDATE people SET {cols} WHERE id=?", (*fields.values(), pid))
        row = c.execute("SELECT * FROM people WHERE id=?", (pid,)).fetchone()
    return dict(row) if row else None


def kv_get(k: str) -> str | None:
    with conn() as c:
        row = c.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
    return row[0] if row else None


def kv_set(k: str, v: str) -> None:
    with conn() as c:
        c.execute("INSERT INTO kv (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))
