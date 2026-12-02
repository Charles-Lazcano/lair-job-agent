"""Unit tests for the pure logic: no network, no browser, no Claude calls."""
import pytest

from jobbot import auth, db
from jobbot.apply import detect_ats
from jobbot.filters import Filters
from jobbot.tailor import Experience, Project, SkillGroup, Tailored, validate

# ---------------- posting dedupe ----------------

UUID = "571ff25a-1b2c-4d5e-8f90-123456789abc"


@pytest.mark.parametrize("a, b", [
    (f"https://jobs.ashbyhq.com/webAI/{UUID}/application?embed=true", f"https://jobs.ashbyhq.com/webai/{UUID}"),
    (f"https://jobs.lever.co/acme/{UUID}?utm_source=Simplify", f"https://jobs.lever.co/acme/{UUID}/apply"),
    ("https://boards.greenhouse.io/acme/jobs/4012345?gh_src=x", "https://acme.com/careers?gh_jid=4012345"),
])
def test_posting_key_matches_same_posting(a, b):
    assert db.posting_key(a) == db.posting_key(b)


def test_norm_url_strips_tracking():
    assert db.norm_url("https://Example.com/jobs/1/?utm_source=Simplify&ref=Simplify&id=7") == "https://example.com/jobs/1?id=7"


@pytest.mark.parametrize("url, ats", [
    ("https://boards.greenhouse.io/acme/jobs/1", "greenhouse"),
    ("https://jobs.lever.co/acme/x", "lever"),
    ("https://jobs.ashbyhq.com/acme/x", "ashby"),
    ("https://acme.wd5.myworkdayjobs.com/x", "workday"),
    ("https://acme.com/careers/1", "generic"),
])
def test_detect_ats(url, ats):
    assert detect_ats(url) == ats


# ---------------- filters ----------------

CFG = {"filters": {
    "locations": ["Austin", "remote"], "exclude_locations": ["Oakland", "canada"],
    "categories": ["Software"], "exclude_titles": [r"\bsenior\b"], "include_titles": ["software|engineer"],
    "intern_titles": [r"\bintern(ship)?\b"],
}}


def test_location_any_allowed_area_keeps_job():
    f = Filters(CFG)
    assert f.location_ok("Oakland, CA; Austin, TX")
    assert not f.location_ok("Oakland, CA")
    assert not f.location_ok("Remote, Canada")
    assert f.location_ok(["Remote (US)"])


def test_titles_and_kind():
    f = Filters(CFG)
    assert not f.title_ok("Senior Software Engineer")
    assert f.title_ok("Software Engineer")
    assert f.include_ok("Backend Engineer") and not f.include_ok("Account Executive")
    assert f.kind("Software Engineering Intern") == "intern"
    assert f.kind("Software Engineer, New Grad") == "newgrad"


# ---------------- no-fabrication validator ----------------

BASE = """Jane Doe
Software Engineer Intern  Acme  Jun. 2025 -- Aug. 2025
Cut API latency by 30% with Redis caching
Projects: Widget | Python, FastAPI  Mar. 2026 -- Present
Skills: Python, FastAPI, Redis, SQL"""


def _resume(bullet="Cut API latency by 30% with Redis caching", company="Acme", tech=("Python",), skills=("Python",)):
    bullets = [bullet, "Built REST endpoints", "Wrote unit tests"]
    return Tailored(
        experience=[Experience(role="Software Engineer Intern", company=company, location="", dates="Jun. 2025 -- Aug. 2025", bullets=bullets)],
        projects=[Project(name="Widget", tech=list(tech), dates="Mar. 2026 -- Present", bullets=bullets)],
        skills=[SkillGroup(label="Languages", items=list(skills))], gaps=[])


def test_validator_accepts_true_resume():
    _, problems = validate(_resume(), BASE)
    assert problems == []


def test_validator_rejects_invented_number_and_company():
    _, problems = validate(_resume(bullet="Cut API latency by 45% with Redis caching", company="Globex"), BASE)
    assert any("45" in p for p in problems)
    assert any("Globex" in p for p in problems)


def test_validator_drops_unknown_skills_into_gaps():
    t, _ = validate(_resume(tech=("Python", "Kubernetes"), skills=("Python", "Rust")), BASE)
    assert t.projects[0].tech == ["Python"]
    assert t.skills[0].items == ["Python"]
    assert {"Kubernetes", "Rust"} <= set(t.gaps)


# ---------------- school + race matching ----------------

@pytest.fixture
def profile(monkeypatch):
    from jobbot import submit
    p = {"school_aliases": ["University of Example - Austin", "UEA"], "race_fallback": ["Two or More Races"]}
    monkeypatch.setattr(submit, "settings", lambda: {"profile": p})
    return submit


def test_school_exact_or_alias_only(profile):
    ok = profile.school_ok
    school = "University of Example at Austin"
    assert ok("The University of Example at Austin.", school)
    assert ok("University of Example - Austin", school)
    assert ok("University of Example at Austin (UEA)", school)
    assert not ok("University of Example Health Center - Austin", school)
    assert not ok("University of Example at Austin (Medical School)", school)


def test_race_answer_then_fallback(profile):
    r = profile.race_option
    assert r("Race", "Asian", ["White", "Asian (Not Hispanic or Latino)"]) == "Asian (Not Hispanic or Latino)"
    assert r("What is your race?", "Asian", ["White", "Two or More Races"]) == "Two or More Races"
    assert r("Race", "Asian", ["White"]) is None
    assert r("Favorite color", "Asian", ["Asian"]) is None


# ---------------- local auth ----------------

def test_password_hash_and_session(monkeypatch):
    monkeypatch.setenv("JOBBOT_SECRET", "test-secret")
    monkeypatch.setenv("JOBBOT_PASSWORD_HASH", auth.hash_password("correct horse"))
    assert auth.check_password("correct horse")
    assert not auth.check_password("wrong")
    tok = auth.make_session()
    assert auth.valid_session(tok)
    exp, sig = tok.split(".")
    assert not auth.valid_session(f"{int(exp) + 1}.{sig}")   # tampered expiry
    assert not auth.valid_session("garbage")
