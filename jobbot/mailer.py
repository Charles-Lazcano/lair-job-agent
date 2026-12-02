"""Gmail outreach for the autopilot.

* Sends from YOUR Gmail via the Gmail API (OAuth; you approve once in the browser).
* Only emails addresses that are either entered by you or found + verified by Hunter.io (HUNTER_API_KEY).
  It never guesses address patterns.
* One email per person, ever, unless they reply. Anyone who replies "no" / opts out is never contacted again.
* Every email ends with an opt-out line. Caps, quiet hours and DRY_RUN are enforced by the autopilot.
"""
from __future__ import annotations

import base64
import re
import time
from email.mime.text import MIMEText

import httpx
from pydantic import BaseModel

from . import db
from .config import DATA, env, settings

CLIENT = DATA / "gmail_client.json"   # OAuth client (Desktop app) from Google Cloud Console
TOKEN = DATA / "gmail_token.json"
SCOPES = ["https://www.googleapis.com/auth/gmail.send", "https://www.googleapis.com/auth/gmail.readonly"]
OPT_OUT_LINE = "If you'd rather not hear from me, just reply and I won't follow up."
NO_RE = re.compile(r"\b(not interested|no thanks|no thank you|unsubscribe|remove me|stop (emailing|contacting)|"
                   r"don'?t (email|contact)|please don'?t|take me off|not hiring|no longer)\b", re.I)


# ---------------- Gmail auth ----------------

def gmail_status() -> dict:
    return {"client_file": CLIENT.exists(), "connected": TOKEN.exists()}


def _creds():
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    if not TOKEN.exists():
        raise RuntimeError("Gmail is not connected. Settings > Connect Gmail.")
    creds = Credentials.from_authorized_user_file(str(TOKEN), SCOPES)
    if not creds.valid:
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
            TOKEN.write_text(creds.to_json(), encoding="utf-8")
        else:
            raise RuntimeError("Gmail token is invalid. Reconnect Gmail in Settings.")
    return creds


def connect_gmail() -> dict:
    """Opens Google's consent page in your browser (blocking until you approve)."""
    from google_auth_oauthlib.flow import InstalledAppFlow
    if not CLIENT.exists():
        raise RuntimeError(f"Missing {CLIENT}. Create an OAuth client (Desktop app) in Google Cloud Console, "
                           "enable the Gmail API, download the JSON and save it there.")
    flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT), SCOPES)
    creds = flow.run_local_server(port=0, open_browser=True)
    TOKEN.write_text(creds.to_json(), encoding="utf-8")
    return gmail_status()


def _service():
    from googleapiclient.discovery import build
    return build("gmail", "v1", credentials=_creds(), cache_discovery=False)


def my_address() -> str:
    return _service().users().getProfile(userId="me").execute()["emailAddress"]


# ---------------- finding addresses ----------------

def find_email(person: dict) -> tuple[str | None, str]:
    """Return (email, source). Uses a saved email first, then Hunter.io email-finder (verified only)."""
    if person.get("email"):
        return person["email"], "manual"
    key = env("HUNTER_API_KEY")
    if not key:
        return None, "no HUNTER_API_KEY"
    parts = person["name"].split()
    if len(parts) < 2:
        return None, "need first + last name"
    r = httpx.get("https://api.hunter.io/v2/email-finder", timeout=20, params={
        "company": person["company"], "first_name": parts[0], "last_name": parts[-1], "api_key": key})
    if r.status_code != 200:
        return None, f"hunter {r.status_code}"
    d = r.json().get("data") or {}
    status = ((d.get("verification") or {}).get("status") or "").lower()
    if d.get("email") and (status == "valid" or (d.get("score") or 0) >= 90):
        return d["email"], f"hunter (score {d.get('score')}, {status or 'unverified'})"
    return None, "hunter: no verified address"


# ---------------- writing ----------------

class Email(BaseModel):
    subject: str
    body: str


def draft_email(job: dict, person: dict, background: str, previous: Email | None = None,
                review_notes: str | None = None) -> Email:
    from . import llm
    from .tailor import guidance
    p = settings().get("profile", {})
    g = guidance()
    instructions = f"""Write a short cold email from a student job seeker (me) to the person in the user message.
Rules:
- 90-140 words. Plain text. Friendly, specific, no flattery, no em dashes, no "I hope this finds you well".
- First line: why you're writing to THIS person (their role). Mention the specific role.
- One or two real things from the background below that match the role. Never invent anything.
- Recruiter: ask about next steps or who owns the req. Engineer: ask one short question about the team. Leader: brief interest in the team.
- End with a one-line ask, then sign off exactly as:
{p.get('first_name')} {p.get('last_name')}
{p.get('school')}, {p.get('degree')} ({p.get('graduation')})
{p.get('website') or ''}
- Do NOT include any opt-out line; it is added automatically.
Return JSON only.""" + (f"\n\nMy guidance (follow it, but never invent anything):\n{g}" if g else "")
    system = llm.system_blocks(instructions, "My background:\n" + background[:6000])   # cached prefix
    user = (f"To: {person['name']} ({person['role_type']}, \"{person['headline']}\") at {job['company']}.\n"
            f"Role: {job['title']} ({job.get('location') or ''}). Posting: {job['url']}")
    if previous is not None and review_notes:
        prev_body = previous.body.replace(OPT_OUT_LINE, "").rstrip()
        user += (f"\n\nYOUR PREVIOUS DRAFT:\nSubject: {previous.subject}\n\n{prev_body}\n\n"
                 "A SECOND REVIEWER (Codex) LEFT THESE NOTES. Rewrite the email applying the correct ones; ignore any "
                 "that would need a fact not in my background:\n" + review_notes)
    e = llm.parse("email", "main", system, user, Email, job_id=job["id"])
    e.body = e.body.rstrip() + "\n\n" + OPT_OUT_LINE
    return e


# ---------------- sending + replies ----------------

def already_contacted(email: str) -> bool:
    return bool(db.rows("SELECT 1 FROM email_contacts WHERE lower(email)=lower(?) AND (sent_at IS NOT NULL OR opted_out=1)", (email,)))


def send(to: str, subject: str, body: str) -> dict:
    msg = MIMEText(body, "plain", "utf-8")
    msg["to"], msg["subject"] = to, subject
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    return _service().users().messages().send(userId="me", body={"raw": raw}).execute()


def check_replies() -> list[dict]:
    """Mark contacts who replied; opt them out if the reply says no. Returns new replies."""
    if not TOKEN.exists():
        return []
    svc, me = _service(), None
    out = []
    for c in db.rows("SELECT * FROM email_contacts WHERE thread_id IS NOT NULL AND replied=0"):
        th = svc.users().threads().get(userId="me", id=c["thread_id"], format="full").execute()
        msgs = th.get("messages", [])
        if len(msgs) < 2:
            db.execute("UPDATE email_contacts SET last_checked=? WHERE email=?", (int(time.time()), c["email"]))
            continue
        if me is None:
            me = my_address().lower()
        replies = [m for m in msgs[1:] if me not in next((h["value"].lower() for h in m["payload"]["headers"] if h["name"].lower() == "from"), me)]
        if not replies:
            continue
        snippet = " ".join(m.get("snippet", "") for m in replies)
        opted = bool(NO_RE.search(snippet))
        db.execute("UPDATE email_contacts SET replied=1, opted_out=?, last_checked=? WHERE email=?",
                   (1 if opted else 0, int(time.time()), c["email"]))
        db.log("reply", f"{'opt-out/no from' if opted else 'reply from'} {c['name']} <{c['email']}>: {snippet[:140]}", c["job_id"], c["email"])
        if not opted:
            db.add_needs(c["job_id"], f"reply:{c['email']}", f"Reply from {c['name']}", snippet[:400], [])
        out.append({**c, "opted_out": opted, "snippet": snippet})
    return out


# ---------------- application verification codes ----------------
# Some application sites (Greenhouse's "security code", Workday, others) email a one-time code to the address on
# the application before they accept it. These read that email from YOUR inbox (read-only) so the code can be
# typed into the form. Nothing is sent, and nothing is ever submitted here.

CODE_MAIL_Q = ('newer_than:1d (code OR verification OR verify OR passcode OR "one-time" OR "security code" '
               'OR "confirm your email")')
CODE_WORDS = re.compile(r"(security|verification|confirmation|one[- ]time|access|login|sign[- ]in)?\s*"
                        r"(code|passcode|pin|otp)\b", re.I)
CODE_SUBJECT = re.compile(r"\b(security|verification|verify|confirmation|one[- ]time|access) (code|passcode)|"
                          r"\b(your|the) code\b|\bpasscode\b|verify your (email|identity|application)", re.I)
NOT_CODES = {"below", "above", "field", "please", "enter", "code", "your", "this", "that", "here", "expires",
             "minutes", "application", "security", "verification", "email", "paste", "copy", "into", "from"}


def _plain(payload: dict) -> str:
    """All text/plain (else text/html, tags stripped) parts of a Gmail message payload."""
    out, html = [], []

    def walk(p):
        data = (p.get("body") or {}).get("data")
        mt = p.get("mimeType", "")
        if data and mt.startswith("text/"):
            t = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")
            (out if mt == "text/plain" else html).append(t)
        for c in p.get("parts") or []:
            walk(c)
    walk(payload)
    if out:
        return "\n".join(out)
    t = "\n".join(html)
    t = re.sub(r"(?is)<(script|style).*?</\1>", " ", t)
    t = re.sub(r"(?i)<br\s*/?>|</(p|div|tr|td|h\d|li)>", "\n", t)
    t = re.sub(r"<[^>]+>", " ", t)
    return re.sub(r"&nbsp;", " ", t)


def extract_code(text: str) -> str | None:
    """Pull a one-time code out of an email: a 4-10 character token right after 'code'-type wording, or alone on
    its own line. Prefers tokens with digits or mixed case (real codes) over plain words."""
    best, best_score = None, 0
    for m in CODE_WORDS.finditer(text):
        window = text[m.end(): m.end() + 160]
        for k, t in enumerate(re.finditer(r"(?<![A-Za-z0-9])[A-Za-z0-9]{4,10}(?![A-Za-z0-9])", window)):
            tok = t.group(0)
            if tok.lower() in NOT_CODES or k > 12:
                continue
            score = 0
            if re.search(r"\d", tok):
                score += 3
            if re.search(r"[A-Z]", tok) and re.search(r"[a-z]", tok) and len(tok) >= 6:
                score += 2
            if tok.isupper() and len(tok) >= 5:
                score += 2
            if tok.isalpha() and tok.islower():
                score -= 5          # an ordinary word
            line = window[max(0, window.rfind("\n", 0, t.start()) + 1): (window.find("\n", t.end()) + 1 or len(window) + 1) - 1]
            if line.strip() == tok:
                score += 3          # the code on a line by itself
            score -= k * 0.1        # closer to the wording is better
            if score > best_score:
                best, best_score = tok, score
    return best if best_score >= 3 else None


def find_code(since: float, hints: list[str] | None = None) -> str | None:
    """The newest verification code emailed at or after `since` (unix seconds). `hints` (company name, ATS name)
    rank matching emails first. Read-only."""
    if not TOKEN.exists():
        return None
    svc = _service()
    ids = svc.users().messages().list(userId="me", q=CODE_MAIL_Q, maxResults=10).execute().get("messages", [])
    found = []
    for m in ids:
        msg = svc.users().messages().get(userId="me", id=m["id"], format="full").execute()
        at = int(msg.get("internalDate", 0)) / 1000
        if at < since:
            continue
        heads = {h["name"].lower(): h["value"] for h in msg["payload"].get("headers", [])}
        subject = heads.get("subject", "")
        if not CODE_SUBJECT.search(subject):
            continue                  # ads and newsletters ("use code SAVE20") never count
        head = f"{heads.get('from', '')} {subject}".lower()
        hit = sum(1 for h in (hints or []) if h and h.lower() in head)
        if hints and not hit:
            continue                  # must name this company or its application site
        code = extract_code(f"{subject}\n{_plain(msg['payload'])}")
        if code:
            found.append((hit, at, code))
    if not found:
        return None
    found.sort(reverse=True)          # matching company/ATS first, then newest
    return found[0][2]
