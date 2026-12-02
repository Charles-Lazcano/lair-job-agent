"""Answer memory: generic answers are reused and added to the bank; company-specific ones are references only."""
import pytest

from jobbot import memory, submit


@pytest.fixture
def tmp_store(tmp_path, monkeypatch):
    monkeypatch.setattr(memory, "PATH", tmp_path / "learned.json")
    monkeypatch.setattr(submit, "ANSWERS", tmp_path / "answers.yaml")
    return tmp_path


def test_generic_answer_is_reused_and_banked(tmp_store):
    memory.remember("Will you be able to work full-time during the program?", "Yes", "you", {"company": "Acme"})
    assert memory.reuse("Will you be able to work full-time during the program?", "Globex") == "Yes"
    assert submit.answer_for("Will you be able to work full-time during the program?", {}, submit.load_answers()) == "Yes"


def test_company_specific_answer_is_reference_only(tmp_store):
    memory.remember("Why do you want to work at Acme?", "Acme builds robots and I love robots.", "claude", {"company": "Acme"})
    assert memory.reuse("Why do you want to work at Acme?", "Globex") is None
    assert submit.load_answers() == []
    sim = memory.similar(["Why do you want to work at Globex?"])
    assert sim and sim[0]["company_specific"] and sim[0]["company"] == "Acme"


def test_answer_naming_the_company_is_specific(tmp_store):
    assert memory.is_specific("Tell us about yourself", "I want to join Acme because...", "Acme Inc.")
    assert not memory.is_specific("What is your GPA?", "3.0", "Acme Inc.")


def test_newer_answer_wins(tmp_store):
    memory.remember("Preferred start date", "June 2027", "you", None)
    memory.remember("Preferred start date", "May 2027", "you", None)
    assert memory.reuse("Preferred start date") == "May 2027"
    assert submit.answer_for("Preferred start date", {}, submit.load_answers()) == "May 2027"
