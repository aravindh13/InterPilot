"""Phase 8: run.py with every step faked: no network, no AI."""

import os
import re
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from outreach import db, run
from outreach.log import LOCAL
from outreach.tests.fakes import seed

NOW = datetime(2026, 12, 21, 10, 0, tzinfo=LOCAL)


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "t.db")
    db.init_db(c)
    return c


def fake_steps(monkeypatch, calls, stop_at=None):
    """Replace the six steps by fakes that record their name."""
    def make(name, result):
        def step(*a, **kw):
            calls.append(name)
            if name == stop_at[0] and stop_at[1] > 0:
                stop_at[1] -= 1
                raise db.Stop("daily limit")
            return result
        return step
    monkeypatch.setattr(run.find, "import_file", make("import", "imported"))
    monkeypatch.setattr(run.clean, "run", make("clean", {"moved": 1}))
    monkeypatch.setattr(run.read, "run", make("read", {"moved": 1}))
    monkeypatch.setattr(run.scout, "run", make("scout", {"moved": 1}))
    monkeypatch.setattr(run.contact, "run", make("contact", {"moved": 1}))
    monkeypatch.setattr(run.write, "run", make("write", {"moved": 1, "held": 0}))


CTX = SimpleNamespace(rules=None, keywords=None, fetcher=None, client=None, profile={},
                      strategy=None, budget=None, contact_ctx=None, wctx=None,
                      scout_model="m", batch=5)


def test_steps_run_in_order_and_import_only_with_a_file(conn, monkeypatch):
    calls = []
    fake_steps(monkeypatch, calls, stop_at=("none", 0))
    run.run_all(conn, CTX, Path("x.csv"), "outscraper")
    assert calls == ["import", "clean", "read", "scout", "contact", "write"]
    calls.clear()
    run.run_all(conn, CTX)
    assert calls == ["clean", "read", "scout", "contact", "write"]


def test_stop_midway_then_rerun_continues(conn, monkeypatch):
    calls = []
    fake_steps(monkeypatch, calls, stop_at=["scout", 1])
    with pytest.raises(db.Stop):
        run.run_all(conn, CTX)
    assert calls == ["clean", "read", "scout"]          # contact and write never ran
    calls.clear()
    run.run_all(conn, CTX)                              # same command again
    assert calls == ["clean", "read", "scout", "contact", "write"]


def test_run_never_approves_or_sends():
    src = Path(run.__file__).read_text(encoding="utf-8")
    assert not re.search(r"approve|\.send\(|smtplib|status\s*=\s*'(sending|sent|approved)'",
                         src.replace("never approves", "").replace("Never approves", ""))


def test_lock_refuses_a_second_run(tmp_path):
    lock = tmp_path / "run.lock"
    assert db.acquire_lock(lock, NOW) and not db.acquire_lock(lock, NOW)
    db.unlock(lock)
    assert db.acquire_lock(lock, NOW)


def test_a_lock_of_a_program_that_is_gone_is_free(tmp_path):                    # B13
    lock, now = tmp_path / "run.lock", datetime.now(LOCAL)
    ten_ago = (now - timedelta(minutes=10)).timestamp()
    lock.write_text(f"{ten_ago} {os.getpid()}")               # alive: held
    assert db.lock_held(lock) and not db.acquire_lock(lock, now)
    lock.write_text(f"{ten_ago} {0x7FFFFFFC}")                # no such program: free
    assert not db.lock_held(lock) and db.acquire_lock(lock, now)
    db.touch_lock(lock)                                       # keeps our number in the file
    assert lock.read_text().split()[1] == str(os.getpid()) and not db.acquire_lock(lock, now)
    for text in ("", "abc", f"{ten_ago} x"):                      # it died while it wrote the file
        lock.write_text(text)
        assert not db.acquire_lock(lock, now)                 # maybe being written just now
        os.utime(lock, (ten_ago, ten_ago))
        assert db.acquire_lock(lock, now)


def test_backup_is_a_real_copy_and_keeps_seven(conn, tmp_path):
    seed(conn)
    folder = tmp_path / "backups"
    for i in range(9):
        last = run.backup(conn, folder, NOW + timedelta(seconds=i))
    names = sorted(p.name for p in folder.glob("*.db"))
    assert len(names) == 7 and names[-1] == last.name
    assert sqlite3.connect(last).execute("SELECT COUNT(*) FROM mails").fetchone()[0] == 1


def test_summary_counts_stages_and_top_reasons(conn):
    with conn:
        for i in range(7):
            conn.execute("INSERT INTO companies (name, domain, source, stage, reason) "
                         "VALUES (?, ?, 't', 'dropped', ?)", (f"D{i}", f"d{i}.x", f"why{i % 6}"))
        conn.execute("INSERT INTO companies (name, domain, source, stage, reason) "
                     "VALUES ('H', 'h.x', 't', 'held', 'no email')")
    s = run.summary(conn)
    assert s["stages"]["dropped"] == 7 and s["stages"]["held"] == 1
    assert len(s["reasons"]["dropped"]) == 5 and s["reasons"]["dropped"][0] == ("why0", 2)
    assert s["reasons"]["held"] == [("no email", 1)]
    assert "why0" in run.render_summary(s)


def test_estimate_makes_no_ai_call_and_no_visit(conn, monkeypatch):
    seen = []
    monkeypatch.setattr(run.scout, "estimate", lambda *a, **k: {"tokens": 1000})
    monkeypatch.setattr(run.scout, "build_side",
                        lambda *a: SimpleNamespace(context=lambda: "x" * 400))
    monkeypatch.setattr(run.write, "estimate", lambda *a, **k: {
        "mails": 1, "typical_tokens": 3000, "held_before_ai": []})
    with conn:
        for i, st in enumerate(["cleaned", "cleaned", "read", "has_contact"]):
            conn.execute("INSERT INTO companies (name, domain, source, stage) VALUES "
                         "(?, ?, 't', ?)", (f"C{i}", f"c{i}.x", st))
    ctx = SimpleNamespace(profile={}, strategy=None, scout_model="m", provider="groq",
                          wctx=None, client=seen)
    e = run.estimate(conn, ctx, used_today=190_000, tpd=200_000)
    assert e["left"] == {"cleaned": 2, "read": 1, "scouted": 0, "has_contact": 1}
    assert e["scout_tokens"] > 1000 and e["write_tokens"] >= 3000
    assert e["over"] and "OVER" in run.render_estimate(e) and seen == []


def test_review_md_has_everything_to_check(conn, tmp_path):
    (mid,) = seed(conn, score=7, warnings=["RED: topic is too long", "yellow: one more"])
    with conn:
        conn.execute("UPDATE mails SET check_json = '{\"project\": \"Planner X\"}'")
        conn.execute("UPDATE companies SET website = 'https://co1.example' WHERE id = 1")
        conn.execute("INSERT INTO sentences (company_id, url, text, score) VALUES "
                     "(1, 'https://co1.example/a', 'We build robots.', 2.0)")
        conn.execute("INSERT INTO facts (company_id, text, quote, url) VALUES "
                     "(1, 'builds robots', 'We build robots.', 'https://co1.example/a')")
        conn.execute("INSERT INTO companies (name, domain, source, stage) VALUES "
                     "('Fresh', 'f.x', 't', 'cleaned')")
    path = tmp_path / "review.md"
    assert run.make_review(conn, path) == 1            # 'Fresh' is not past cleaned
    text = path.read_text(encoding="utf-8")
    for want in ("Co1", "https://co1.example", "We build robots. (https://co1.example/a)",
                 'quote: "We build robots."', "a@co1.example", "Subject: Paid intern",
                 "- [ ] right site", "- [ ] useful sentences", "- [ ] facts true",
                 "Field: ai_agents", "Pitch used: Planner X",
                 "- RED: topic is too long", "- yellow: one more"):
        assert want in text
    assert "Fresh" not in text


def test_batch_is_passed_to_scout(conn, monkeypatch):
    got = {}
    fake_steps(monkeypatch, [], stop_at=("none", 0))
    monkeypatch.setattr(run.scout, "run", lambda *a, **kw: got.update(kw) or {"moved": 0})
    run.run_all(conn, SimpleNamespace(**{**vars(CTX), "batch": 3}))
    assert got["batch"] == 3


def test_a_local_scout_is_not_counted_against_groq(conn, monkeypatch):
    monkeypatch.setattr(run.scout, "estimate", lambda *a, **k: {"tokens": 150_000})
    monkeypatch.setattr(run.write, "estimate", lambda *a, **k: {
        "mails": 1, "typical_tokens": 3000, "held_before_ai": []})
    ctx = SimpleNamespace(profile={}, strategy=None, scout_model="m", provider="lmstudio", wctx=None)
    e = run.estimate(conn, ctx, used_today=100_000, tpd=200_000)
    assert not e["over"] and "fits today" in run.render_estimate(e)


def test_stop_ends_a_wait_for_the_free_plan_at_once(conn, tmp_path):                # B32
    from outreach import llm
    ctx, state = SimpleNamespace(**vars(CTX)), run.RunState()
    lim = llm.Limiter(conn, "groq", 1, 100, 8000, 200_000, say=lambda t: state.stop.set())
    lim.record(10)                                  # the minute is full: the next call must wait
    ctx.client = llm.GroqProvider("gsk_FAKE", lim)

    def steps(conn, ctx, on_step):
        ctx.client.limiter.acquire(10)
    t = datetime.now()
    run.run_today(conn, ctx, state, tmp_path, NOW, steps=steps, keep_backups=False)
    assert "stopped from the dashboard" in state.result and (datetime.now() - t).seconds < 10
