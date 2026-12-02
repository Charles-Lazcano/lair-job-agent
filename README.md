# The Lair: an AI job-application agent

[![tests](../../actions/workflows/tests.yml/badge.svg)](../../actions/workflows/tests.yml)

The Lair is a local, single-user agent that runs a new-grad and internship job search from start to finish. It
pulls postings from public job lists, scores fit with an LLM, tailors a one-page resume without inventing anything,
fills Greenhouse, Lever and Ashby applications in a real browser, and drafts outreach emails. A person reviews
everything before it goes out. It runs as a FastAPI server with a dashboard drawn in Canvas 2D.

![The Lair: a hooded hacker and the robot reviewer walk to the job dashboard](docs/cave.png)

Walk to the computer and press **E** to open the dashboard. The robot is the Codex reviewer: it walks to its
console while it checks a resume, then reports its verdict.

**Stack:** Python 3.12, FastAPI, SQLite, Playwright, Claude API (Haiku + Sonnet, Message Batches, prompt caching),
Codex CLI as a second reviewer, Gmail API, vanilla JS + Canvas 2D. About 6k lines of Python and 3k of front end.

## What it does

| Stage | How |
|---|---|
| **Ingest** | Pulls ~10k postings from 5 public GitHub job lists (JSON and Markdown tables), filters by title, location and category with configurable regexes, and dedupes the same posting across lists by its ATS job ID. |
| **Score** | Claude Haiku rates fit 0-100 in one nightly Message Batches job (half price). The autopilot only acts on recent postings above a threshold, newest first. |
| **Tailor** | Claude Sonnet reorders and rewords the candidate's real experience into Jake's Resume format (HTML to PDF, plus a `.tex` for Overleaf). A validator rejects any company, date, project or number that isn't in the source resume. |
| **Review** | The Codex CLI checks every tailored resume and email against the source facts, with structured JSON output. Claude revises once; anything still blocked is held for a person. |
| **Apply** | Playwright fills Greenhouse, Lever and Ashby forms: text fields, React comboboxes, radio and checkbox groups, date pickers and file uploads. Free-text questions ("why this role?", cover letters) are drafted from the resume and job description, and every answer is remembered: generic ones are reused on later forms, company-specific ones guide the next draft. Questions it still can't answer go to a **Needs me** queue. |
| **Outreach** | Drafts short emails to recruiters and engineers through the user's Gmail (OAuth), only to verified addresses, inside quiet hours, with an opt-out line. |

## Architecture

```mermaid
flowchart LR
  feeds[Public job lists] --> ingest[ingest.py<br/>filters + dedupe]
  ingest --> db[(SQLite)]
  db --> score[scoring.py<br/>Haiku batch]
  score --> auto[autopilot.py<br/>loop]
  auto --> tailor[tailor.py<br/>Sonnet + validator]
  tailor --> codex[codex_review.py<br/>second model]
  codex -->|ok| submit[submit.py<br/>Playwright]
  codex -->|block| needs[Needs me queue]
  submit -->|unknown question| needs
  auto --> mail[mailer.py<br/>Gmail OAuth]
  ui[Dashboard<br/>FastAPI + Canvas] --> db
  llm[llm.py<br/>token ledger + budget] -.-> score & tailor & mail
```

## Engineering decisions

- **No fabrication, enforced in code.** LLM output is never trusted on its own. `tailor.validate()` checks every
  employer, date, project and number against the base resume, and skills that aren't there move to a "gaps" list.
  A second model reviews for truth, and the autopilot holds anything it blocks.
- **Cost controls.** Every Claude call goes through `llm.py`, which logs tokens and USD to an `llm_usage` table and
  enforces a monthly budget (the autopilot pauses at 100%). Scoring uses the Batches API at half price, and shared
  prompt prefixes are cached.
- **Safe by default.** `DRY_RUN=true` fills forms and screenshots them without submitting. There are daily caps, a
  company blocklist, quiet hours for email, and no automation of LinkedIn messaging. Workday and iCIMS are left to
  the user.
- **Answer memory.** `memory.py` stores every answer that goes into a form. Generic questions are auto-filled next
  time with no LLM call; answers that name a company are only passed to the drafting step as references.
- **Exact matching where mistakes are costly.** School and demographic dropdowns only accept an exact or configured
  match (never a similar-looking campus); otherwise the question goes to the user.
- **Local-only security.** Servers bind to `127.0.0.1`. Login uses a scrypt password hash and an HMAC-signed session
  cookie (`HttpOnly`, `SameSite=Lax`), and first-run setup is only allowed from localhost. File routes reject paths
  outside their folders, and API updates only accept allow-listed fields. Secrets and personal data live in
  gitignored `.env`, `settings.yaml` and `data/`.
- **Idempotent ingest.** The user's status and notes are never overwritten on re-ingest. Postings are keyed by
  normalized URL and ATS job ID, with tracking parameters stripped.

## Quick start

```bash
python -m pip install -r requirements.txt
python -m playwright install chromium
cp .env.example .env              # add ANTHROPIC_API_KEY (or sign in with `ant auth login`)
python -m jobbot serve            # http://localhost:8000; first run creates settings.yaml from the example
```

Fill in your profile in `settings.yaml`, put your real experience in `resumes/base/master.yaml`, run
`python -m jobbot build-resume`, then click **Refresh jobs**. The [usage guide](docs/USAGE.md) covers the
autopilot, Gmail setup, cost settings and the dashboard.

## Tests

```bash
python -m pip install pytest
python -m pytest -q
```

The unit tests cover posting dedupe, ATS detection, filters, the no-fabrication validator, school and demographic
matching, and the password and session code. They make no network, browser or LLM calls, and CI runs them on every
push.

## Project layout

```
app.py                FastAPI server: REST API, auth middleware, file routes
jobbot/
  ingest.py sources/  job list parsers (Simplify, speedyapply, vanshb03, Google Jobs)
  filters.py db.py    regex filters, SQLite schema, URL normalization and ATS posting keys
  scoring.py llm.py   batch fit scoring, Claude client with usage ledger and budget
  tailor.py master.py resume tailoring, validator, Jake's-format HTML/LaTeX rendering
  codex_review.py     second-model review with a JSON schema
  submit.py apply.py  Playwright form filling for Greenhouse / Lever / Ashby
  autopilot.py        background loop: ingest, score, tailor, apply, outreach
  mailer.py people.py Gmail OAuth sending, people search
  auth.py             local login (scrypt + HMAC session)
bridge/               optional local Claude Code chat panel (approval card for every command and edit)
static/               dashboard UI and the Canvas 2D cave scene
tests/                pytest unit tests
```

## License

MIT. See [LICENSE](LICENSE).
