"""refresh.py and strategy --suggest with a fake AI: no key, no network."""

import copy

import pytest
import yaml

from outreach import db, llm, refresh
from outreach.read import keyword_pattern
from outreach.strategy import diff, parse_strategy, render, save, suggest
from outreach.tests.fakes import FakeClient
from outreach.tests.test_scout import STRATEGY, add, answer_all, go, stage
from outreach.tests.test_strategy import PROFILE, field

NEW_PROFILE = {**copy.deepcopy(PROFILE), "skills": PROFILE["skills"] + ["Go"]}
KW = keyword_pattern(["ai", "agents", "llm"])


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "test.db")
    db.init_db(c)
    yield c
    c.close()


def scored(conn):
    """Agentloop scouted; Bolt dropped by score; Cedar dropped by a rule."""
    a = add(conn, "Agentloop AI")
    b = add(conn, "Bolt Labs", hiring=0, can_pay=0, team_size=500)
    c = add(conn, "Cedar Works")
    db.drop(conn, c, "training institute", "rule")
    go(conn, FakeClient(answer_all(**{"Bolt Labs": {"field_fit": 0, "match": 0,
                                                    "best_field": None}})))
    assert stage(conn, a)["stage"] == "scouted"
    assert (stage(conn, b)["stage"], stage(conn, b)["decided_by"]) == ("dropped", "score")
    return a, b, c


def test_no_change_means_nothing_to_do(conn):
    scored(conn)
    client = FakeClient(answer_all())
    plan = refresh.plan_refresh(conn, PROFILE, STRATEGY)
    assert plan["ids"] == [] and plan["tokens"] == 0
    res = refresh.apply_refresh(conn, plan["ids"], client, PROFILE, STRATEGY, KW,
                                llm.Budget(100_000))
    assert (res["moved"], res["dropped"], res["held"], res["replaced"]) == (0, 0, 0, [])
    assert client.requests == []


def test_new_resume_picks_score_decisions_only(conn, tmp_path):
    a, b, c = scored(conn)
    with conn:  # even with an old version, a rule drop is never scored again
        conn.execute("UPDATE companies SET profile_version = 'old' WHERE id = ?", (c,))
    plan = refresh.plan_refresh(conn, NEW_PROFILE, STRATEGY)
    assert sorted(plan["ids"]) == [a, b] and plan["tokens"] > 0
    client = FakeClient(answer_all())
    refresh.apply_refresh(conn, plan["ids"], client, NEW_PROFILE, STRATEGY, KW,
                          llm.Budget(100_000))
    assert len(client.requests) == 1
    assert stage(conn, b)["stage"] == "dropped"          # scored again, still too weak
    assert stage(conn, c)["reason"] == "training institute"  # rule drop untouched


def test_contacted_and_sent_never_touched(conn, tmp_path):
    a, b, _ = scored(conn)
    contacted = tmp_path / "contacted.csv"
    contacted.write_text("company,domain,contact,channel,date\n"
                         "Agentloop AI,agentloopai.example,x,email,2026-12-01\n",
                         encoding="utf-8")
    plan = refresh.plan_refresh(conn, NEW_PROFILE, STRATEGY, contacted)
    assert plan["ids"] == [b]
    # A sent mail also protects a company
    conn.execute("INSERT INTO contacts (company_id, email, source_url, rank) "
                 "VALUES (?, 'x@boltlabs.example', 'https://boltlabs.example/team', 1)", (b,))
    conn.execute("INSERT INTO mails (contact_id, kind, subject, body, status) "
                 "VALUES (1, 'first', 's', 'b', 'sent')")
    conn.commit()
    assert refresh.plan_refresh(conn, NEW_PROFILE, STRATEGY, contacted)["ids"] == []


# ---------------------------------------------------------------- strategy --suggest

def suggestion(**kw):
    f = field()
    f.update(kw)
    return {"version": 1, "fields": [f]}


def test_suggest_checked_and_keeps_resume_link():
    current = parse_strategy({"version": 1, "fields": [field(
        resume_link="https://drive.example/cv")]}, PROFILE)
    client = FakeClient(suggestion(resume_link="TODO"))
    new = suggest(client, PROFILE, current, llm.Budget(100_000))
    assert new.fields[0].resume_link == "https://drive.example/cv"   # code keeps Aravind's link
    text = client.all_text()
    assert "me@example.com" not in text and "60%" not in text


def test_suggest_without_support_refused():
    bad = suggestion(supported_by={"skills": ["AI Agents"], "projects": ["Made Up"]})
    client = FakeClient(bad, bad)
    assert suggest(client, PROFILE, None, llm.Budget(100_000)) is None
    assert len(client.requests) == 2  # asked once more with the check's error
    assert "not in profile.yaml" in client.requests[1]["messages"][2]["content"]


def test_suggest_with_safety_key_refused():
    bad = {"version": 1, "daily_limit": 50, "fields": [field()]}
    assert suggest(FakeClient(bad), PROFILE, None, llm.Budget(100_000)) is None


def test_diff_and_save_only_after_yes(tmp_path):
    path = tmp_path / "strategy.yaml"
    path.write_text(render(STRATEGY), encoding="utf-8")
    new = parse_strategy(suggestion(name="AI agents and LLM apps"), PROFILE)
    d = diff(path.read_text(encoding="utf-8"), render(new))
    assert "+  name: AI agents and LLM apps" in d
    before = path.read_text(encoding="utf-8")
    # "no" = save() is simply not called; the file stays as it was
    assert path.read_text(encoding="utf-8") == before
    backup = save(path, render(new), tmp_path / "backups")
    assert backup.read_text(encoding="utf-8") == before
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert loaded["fields"][0]["name"] == "AI agents and LLM apps"
    assert parse_strategy(loaded, PROFILE)
