# The Lair: full usage guide

## Setup (once)

```bash
pip install -r requirements.txt
python -m playwright install chromium
copy .env.example .env        # macOS/Linux: cp .env.example .env
```

1. **API key:** put your key in `.env` as `ANTHROPIC_API_KEY=...`. The model defaults to `claude-sonnet-5-5` (`JOBBOT_MODEL`).
   Optional: `SERPAPI_KEY` turns on Google Jobs and makes people search reliable.
2. **Resumes:** drop `swe_resume.pdf` into `resumes/base/` (or build it: `python -m jobbot build-resume`). The bot extracts their text once
   (it re-extracts when you replace the file).
3. **Profile:** run the app once (it copies `settings.example.yaml` to `settings.yaml`, which is gitignored), then fill in
   your profile there. Filters and search terms live there too. The file is re-read on every ingest.
4. **Browser login (for LinkedIn / Handshake / prefill):** start the app, click **Login window**, then log into
   LinkedIn and Handshake in the window that opens. The session is saved in `data/browser-profile`.
   No passwords are stored anywhere in this project. Then set `linkedin: true` / `handshake: true` under `sources:`.

## Run

- **Desktop app (Windows):** make a shortcut to `open-lair.vbs`. It opens an app window on a loading screen and starts the
  server hidden in the background (log: `data/server.log`). Closing the window leaves the server running.
  Stop it with `stop-lair.ps1`.
- Or: `run.bat` (Windows), `./run.sh` (macOS/Linux), or `python -m jobbot serve`, then open http://localhost:8000.
- CLI ingest: `python -m jobbot ingest` (add `--no-browser` to skip LinkedIn/Handshake).

## First run: login

Open The Lair. The first time, it asks you to **create a password** (only allowed from this computer). The scrypt
hash goes into `.env` as `JOBBOT_PASSWORD_HASH`. Change it later with `python -m jobbot set-password`.

## The cave (third person)

An HD pixel-art cave drawn entirely in code (`static/cave3p.js`, 640x360 scaled up crisply). The camera follows
behind your hooded hacker (with a robot sidekick, the Codex reviewer), who stands at the start of a stone bridge over a chasm. At the far end, on a round platform,
is the computer with a **giant screen** hanging above it. The screen shows live numbers: applications, autopilot
state, monthly cost, jobs and activity.

**W A S D** or the arrow keys walk, **Shift** runs. Walk up to the desk and press **E**, or click the giant screen:
the hero sits down, the camera rises and pushes into the screen, and the computer UI opens. **Esc** brings you back
out. Corner buttons: **Sound** (generated cave water, off by default) and **Quality** (Low turns off particles and
glows and halves the floor resolution). If the floor pass can't hold 60 fps, it switches to half resolution on its
own. `?debug` shows fps and camera numbers; `?side` loads the older side-view cave (`static/cave2d.js`).

## Autopilot

The autopilot works while you're **away**: no mouse/keyboard input for `idle_minutes` (default 10), the **Away**
toggle is on, or the window is closed (the server keeps running). Your character walks to the computer and sits,
and the screens show the live log. Every minute it:

1. ingests new jobs every 2 hours
2. scores jobs 0-100 with Claude and acts only on jobs at or above `fit_threshold`, newest postings first (`max_post_age_days`)
3. tailors the resume (truthful-only rules unchanged)
4. **auto-submits on Greenhouse, Lever and Ashby** only when *every* required question can be answered from your
   profile or `data/answers.yaml`. Anything else (essays, salary, screening questions, consent boxes, captchas, login
   walls) goes to **Needs me** with the questions listed. Answer them there once: the answers are saved to
   `data/answers.yaml` and the job is retried. Workday/iCIMS go to Needs me. A screenshot is saved per application
   (`data/screenshots/`).
5. emails recruiters/engineers/leaders through **your Gmail** (OAuth) during quiet hours (8am-6pm Central,
   weekdays), only to addresses you entered or that Hunter.io returns as verified. One email per person; replies are
   checked, and anyone who says no is never contacted again. Every email ends with an opt-out line.

Safety rails (in `settings.yaml > autopilot`): daily caps (25 applications, 20 emails), quiet hours, blocklist,
never applying twice to the same company + role. **Pause autopilot** in the UI or `python -m jobbot pause`
(`resume` to undo). Errors, captchas and login walls raise a Windows notification and a Needs-me item.
When you come back, the computer shows a **While you were away** report.

**`DRY_RUN=true` is the default** (in `.env`): the autopilot fills forms and screenshots them, and logs the emails it
would send, but submits and sends nothing. Set `DRY_RUN=false` when you've reviewed a few dry runs.

LinkedIn messaging/connection automation is **not included** (LinkedIn bans accounts that automate it).

### Gmail setup (for outreach)
1. Google Cloud Console: create a project, enable the **Gmail API**, create an **OAuth client ID (Desktop app)**.
2. Download the JSON and save it as `data/gmail_client.json`.
3. In The Lair: Settings > **Connect Gmail** and approve in the browser.
Optional: `HUNTER_API_KEY` in `.env` to find verified work emails.

## How to use it

| Button | What happens |
|---|---|
| Refresh jobs | Runs every enabled source: Simplify JSON, speedyapply tables, Google Jobs (if keyed), LinkedIn and Handshake (if enabled). Your status and notes are never overwritten. |
| Fetch JD | Downloads the job description (httpx first, headless browser for JS pages like Workday). |
| Tailor resume | Claude reorders and rewords your real experience. Code then checks every employer, date, project and number against your base resume and rejects anything invented. Skills you don't have go into **Gaps**. Output: `resumes/tailored/<Company>_<Title>.pdf`, one page. |
| Find people | Searches for recruiters, engineers and eng leaders, then drafts a note under 300 characters for each. Use Copy, send it yourself, then click Mark contacted. |
| Auto-apply (dry run) | Runs the autopilot submitter on one job and always stops before Submit, with a screenshot. |
| Open & prefill | Opens the posting in the bot browser, detects the ATS (Greenhouse, Lever, Ashby, Workday, iCIMS, generic), fills what it can and attaches the resume. **It stops there.** Checkboxes, radios and EEO questions are left for you. |
| Mark applied | Records `applied_at`. |


## Cost controls

Every Claude API call goes through `jobbot/llm.py`:

| Feature | Model (`.env`) | Cap | Notes |
|---|---|---|---|
| Fit scoring | `MODEL_CHEAP` (claude-haiku-5-5) | 300 tokens | One **Message Batches** job per night (half price) after `autopilot.batch_hour`; a live Haiku call only when you open a job the batch hasn't scored |
| Resume tailoring | `MODEL_MAIN` (claude-sonnet-5-5) | 2,000 | |
| Outreach notes / emails | `MODEL_MAIN` | 400 | |
| Form answers | `MODEL_MAIN` | 500 | Only questions the code couldn't match from your profile + answers bank, sent as text. Answers must cite a fact; anything else stays in Needs me |

* Your base resume, profile, answers bank and the instructions go first as `system` blocks marked `cache_control`, so
  repeat calls read them from the prompt cache (cheap). Very short prefixes are below the API's minimum cache size and
  simply don't cache.
* Thinking is off on these routes and outputs are JSON-only.
* Every call is logged to the `llm_usage` table with tokens and USD cost, from the price table in `settings.yaml > prices`
  (batch = half; cache writes 1.25x, cache reads 0.1x the input price).
* `settings.yaml > budget`: a monthly cap and an optional daily cap. At 80% a banner appears; at 100% the autopilot pauses itself and
  Claude-backed buttons ask "Over budget. Run anyway?". Only you can change the budget, caps and dry run
  (Settings > Safety settings).
* **Costs** page: today / month / projected, by feature and model, cost per application, SerpAPI count, vision fallbacks.
  The month's spend is in the computer's top bar.
* SerpAPI: counted against the free 250/month and skipped at 240. DuckDuckGo stays the default for people search
  (SerpAPI is only a fallback when DDG blocks).
* Forms that can't be parsed at all are screenshotted, logged as `vision_fallback` and sent to Needs me (no vision
  form-filling is done).

## Resumes: Jake's format, reviewed by Codex

* **Format.** Tailored resumes use Jake's Resume layout (Education, Experience, Projects, Technical Skills; no
  summary) in Computer Modern, one page. Each PDF in `resumes/tailored/` has a `.tex` next to it filled into Jake's
  real LaTeX template, for Overleaf ("LaTeX for Overleaf" link in the job panel).
* **Your inputs.** `resumes/base/swe_resume.pdf` (built from `resumes/base/master.yaml`) is the source of truth.
  `resumes/base/experience.md` adds more true facts (older jobs, project details, LinkedIn text).
  `resumes/guidance.md` says how you want things written. Claude and Codex both read it.
  Education extras (`school_location`, `education_start`, `gpa`, `coursework`) are in `settings.yaml` under profile.
* **Codex review.** After Claude tailors a resume or drafts an email or LinkedIn note, the Codex CLI (`codex exec`,
  your ChatGPT login, read-only, nothing saved) reviews it for truth against your resume, fit to the posting,
  Jake's style and your guidance. On "fix" or "block", Claude rewrites once with the notes and Codex checks the
  rewrite. The autopilot never submits a resume or sends an email that Codex marks "block" (it goes to Needs me),
  and holds when Codex can't run (`codex.on_error`). Dry runs always continue. The review shows in the job panel,
  and "Review with Codex" reruns it. Settings are under `codex:` in `settings.yaml`.
* The code still rejects any company, date, project, number or skill that isn't in your inputs, whatever Claude
  or Codex says.

## Claude Code chat (inside the computer)

Press **Ctrl+`** or click **Claude** in the sidebar. You chat with Claude Code about this project; it edits the code and
the app updates in place (CSS hot-reloads, JS/HTML reload the page and reopen the chat, Python restarts the app via
`uvicorn --reload`).

* Runs in a separate process, `bridge/claude_bridge.py` on **localhost:8766**, so app
  restarts don't kill the chat. It uses your installed Claude Code login (your plan), never the API key.
* Same login cookie as the app; only accepts connections from the app's own page.
* **Every Bash command** and **every file edit** shows an Approve / Deny card with the exact command or a diff. The
  "Auto-approve edits for this session" checkbox (off by default) skips the card for edits only.
* Enforced in code by the bridge: no reading `.env` or `data/browser-profile`, no files outside the project, no
  `git push`, and no changes to DRY_RUN, budgets, prices, caps or LinkedIn settings.
* The project is its own git repo. Before Claude edits, uncommitted work is snapshotted; each Claude turn becomes one
  commit. **Undo last change** reverts the last Claude commit. Esc interrupts a run; **New session** starts fresh.
* Quick actions: Explain last error, Restyle…, and **Fix this** on any error row in the Autopilot activity feed.

## Uptime

* Settings > Uptime: **Keep the PC awake while the autopilot is on** (Windows `SetThreadExecutionState`, macOS `caffeinate`).
* `run_autopilot.bat` / `run_autopilot.sh` start the app and the chat bridge in the background.
* Start at login, Windows (run once):
  `schtasks /create /tn "Lair Autopilot" /sc onlogon /rl limited /tr "\"C:\path\to\jobbot\run_autopilot.bat\""`
  (remove: `schtasks /delete /tn "Lair Autopilot" /f`).
* Start at login, macOS: save as `~/Library/LaunchAgents/com.lair.autopilot.plist`, then
  `launchctl load ~/Library/LaunchAgents/com.lair.autopilot.plist`:
  ```xml
  <?xml version="1.0" encoding="UTF-8"?>
  <plist version="1.0"><dict>
    <key>Label</key><string>com.lair.autopilot</string>
    <key>ProgramArguments</key><array><string>/bin/sh</string><string>/path/to/jobbot/run_autopilot.sh</string></array>
    <key>RunAtLoad</key><true/>
  </dict></plist>
  ```

## Notes and limits

- **People search:** DuckDuckGo often rate-limits automated searches. If you see "DuckDuckGo is rate-limiting",
  add `SERPAPI_KEY` or use the recruiter/engineer/leader search links in the drawer.
- **Workday / iCIMS** usually need an account before the form appears. Prefill fills whatever is on screen.
- LinkedIn and Handshake sources are read-only. They harvest links and card text only, cap at 50 per run, and wait 2 to 5 seconds between pages.

## Layout

```
app.py                 FastAPI server + API
jobbot/
  config.py db.py filters.py ingest.py
  sources/github_lists.py linkedin.py handshake.py google_jobs.py
  tailor.py people.py apply.py browser.py
  auth.py scoring.py submit.py mailer.py autopilot.py notify.py
static/                index.html, ui.css, ui.js (computer UI), cave3p.js (third-person cave), cave2d.js (side view, ?side), cursor.js, login.html
loading.html, open-lair.vbs/.ps1, start-lair.ps1, stop-lair.ps1, lair.ico   desktop app launcher
templates/resume.html  one-page ATS resume template
settings.example.yaml  profile, filters, searches, sources (copied to settings.yaml)
tests/                 pytest unit tests (no network)
```

Restyling: the computer UI's colors and fonts are CSS variables at the top of `static/ui.css` (accent `#4fe3d1`). The cave's world layout (bridge, platform, desk, giant screen `GS`, lamps) is under "world" near the top of `static/cave3p.js`.
