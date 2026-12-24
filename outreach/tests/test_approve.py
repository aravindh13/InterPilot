"""Phase 7: approve, resume link, marks and status. No network, no AI."""

from types import SimpleNamespace

import pytest
import yaml

from outreach import approve, db, mark, send, status
from outreach.config import Settings
from outreach.strategy import StrategyError, check_link, set_resume_link
from outreach.tests.fakes import BODY, LINK, seed
from outreach.tests.test_send import MONDAY
from outreach.tests.test_write import ML, PROFILE, field


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "t.db")
    db.init_db(c)
    return c


def row(conn, mid=1):
    return approve.load(conn, mid)


def answers(*a):
    it = iter(a)
    return lambda _: next(it)


def review(conn, *a, **kw):
    return approve.review(conn, "v1", {LINK}, ask=answers(*a), say=lambda _: None, **kw)


def test_approve_saves_the_hash(conn):
    seed(conn)
    assert review(conn, "y")["approved"] == 1
    m = row(conn)
    assert m["status"] == "approved"
    assert m["approved_hash"] == db.text_hash(m["subject"], m["body"], m["email"])


def test_red_warning_needs_the_word_true(conn):
    seed(conn, warnings=["RED: claim not proven"])
    with pytest.raises(approve.Refused):
        approve.approve(conn, 1, "v1")
    assert review(conn, "y", "yes", "s")["approved"] == 0
    assert review(conn, "y", "true")["approved"] == 1


def test_refusals(conn):
    seed(conn, body=BODY.replace(f"My resume: {LINK}", "My resume: TODO"))
    seed(conn, not_ready="resume link missing")
    seed(conn, body=BODY + "\nPREVIEW:")
    seed(conn, version="old")
    for mid in (1, 2, 3, 4, 99):          # 99: a preview is not a row
        with pytest.raises(approve.Refused):
            approve.approve(conn, mid, "v1")


def test_reject_needs_a_reason(conn):
    seed(conn)
    assert review(conn, "n", "", "n", "not a fit")["rejected"] == 1
    assert row(conn)["status"] == "rejected"


def test_edit_runs_code_checks_and_counts_as_fixed_by_hand(conn):
    seed(conn)
    review(conn, "e", "q", edit=lambda t: t.replace("word word", "word 99"))
    m = row(conn)
    assert m["status"] == "passed" and m["fixed_by_hand"] == 1 and m["approved_hash"] is None
    assert any("number 99" in w for w in m["warning_list"])


def test_a_never_mention_phrase_in_a_hand_edit_is_red(conn):
    seed(conn)
    review(conn, "e", "q", edit=lambda t: t.replace("word word", "word V1", 1), never=["v1"])
    assert any("never-mention" in w for w in row(conn)["warning_list"])


def test_auto_approve_skips_warnings_and_review_mode(conn):
    old = seed(conn, 50)                # the review period that earns auto mode
    with conn:
        conn.execute("UPDATE mails SET status = 'sent'")
    a, _ = seed(conn)[0], seed(conn, warnings=["yellow: long"])
    assert approve.auto_approve(conn, "review", "v1") == []
    assert approve.auto_approve(conn, "auto", "v1") == [a]


def test_auto_approve_waits_for_the_mode_gate(conn):
    seed(conn)
    assert approve.auto_approve(conn, "semi", "v1") == []
    assert "0 of 20" in approve.mode_problem(conn, "semi")


def strategy_file(tmp_path):
    p = tmp_path / "strategy.yaml"
    p.write_text("# keep me\n" + yaml.safe_dump({"version": 1, "fields": [field(), ML]},
                                                sort_keys=False), encoding="utf-8")
    return p


def ok(url):
    return 200, url, "<html>cv</html>"


@pytest.mark.parametrize("url, fetch", [
    ("http://example.com/cv", ok),
    (LINK, lambda u: (404, u, "")),
    (LINK, lambda u: (200, "https://accounts.google.com/ServiceLogin", "")),
    (LINK, lambda u: (200, u, '<input type="password">'))])
def test_link_must_be_https_and_open(url, fetch):
    with pytest.raises(StrategyError):
        check_link(url, fetch)


def test_resume_link_updates_unsent_mails_and_removes_approval(conn, tmp_path):
    path = strategy_file(tmp_path)
    assert set_resume_link(path, PROFILE, LINK, "ai_agents", fetch=ok) == ["ai_agents"]
    assert path.read_text(encoding="utf-8").startswith("# keep me")
    seed(conn, status="approved", body=BODY.replace(LINK, "https://example.com/old.pdf"))
    s = SimpleNamespace(fields=[SimpleNamespace(id="ai_agents", resume_link=LINK)])
    assert approve.relink(conn, s) == {"updated": 1, "approval_removed": 1}
    m = row(conn)
    assert LINK in m["body"] and m["status"] == "passed" and m["approved_hash"] is None


def test_refresh_drops_an_approved_mail(conn):
    seed(conn, status="approved")
    with conn:
        conn.execute("UPDATE companies SET stage = 'scouted'")
    (old,) = db.reopen_for_rescore(conn, 1, "refresh")
    assert old["status"] == "approved" and row(conn) is None


def test_bounce_mark_pauses(conn):
    seed(conn, 1, status="approved")
    with conn:
        conn.execute("UPDATE mails SET status = 'sent', sent_at = '2026-12-18T10:00:00+05:30'")
    assert mark.mark(conn, "bounce", 1)["paused"]
    with pytest.raises(ValueError):
        mark.mark(conn, "reply", 9)


def test_status_screen(conn):
    seed(conn, warnings=["RED: x", "yellow: y"])
    seed(conn, status="approved")
    send.set_pause(conn, "because")
    r = status.report(conn, Settings(), MONDAY, "v1")
    assert r["warnings"] == {"red": 1, "yellow": 1} and r["sent_today"] == 0 and r["limit"] == 5
    text = status.render(r)
    for want in ("MODE: dry-run", "passed: 1", "approved: 1", "Pause: because",
                 "python -m outreach.approve", "Fixed by hand"):
        assert want in text


def test_the_terminal_loop_approves_only_the_text_it_showed(conn):          # B3
    (mid,) = seed(conn)

    def ask(prompt):
        if "approve" in prompt and not asked:
            asked.append(1)
            with conn:                          # the dashboard changes it while you read
                conn.execute("UPDATE mails SET body = body || ' x'")
            return "y"
        return "q"
    asked, said = [], []
    counts = approve.review(conn, "v1", ask=ask, say=said.append)
    assert counts["approved"] == 0 and any("changed after you opened it" in s for s in said)
    assert approve.load(conn, mid)["status"] == "passed"


# ---------------------------------------------------------------- B11, B15

def test_a_never_mention_phrase_added_later_stops_approve_and_send(conn, tmp_path):       # B11
    from outreach.clean import make_rules
    from outreach.tests.fakes import FakeGmail
    from outreach.tests.test_send import go
    a, b = seed(conn, 2, body=BODY.replace("word word", "word Secret Shop", 1))
    with pytest.raises(approve.Refused, match="never-mention"):
        approve.approve(conn, a, "v1", links={LINK}, red_ok=True, never=["secret shop"])
    assert review(conn, "y", "q", never=["secret shop"])["approved"] == 0
    approve.approve(conn, b, "v1")                              # before the phrase was added
    gmail = FakeGmail()
    rep = go(conn, tmp_path, gmail, rules=make_rules(["Chennai"], [], [], never=["secret shop"]))
    assert gmail.calls == 0 and "never-mention" in rep.skipped[b] and row(conn, b)["status"] == "passed"


def test_the_rules_for_sending_hold_the_never_mention_list(tmp_path):
    from outreach.clean import load_rules
    (tmp_path / "p.yaml").write_text("name: A\nnever_mention: [secret shop]\n", encoding="utf-8")
    (tmp_path / "c.csv").write_text("company,domain\n", encoding="utf-8")
    assert load_rules(["Pune"], tmp_path / "p.yaml", tmp_path / "c.csv").never == ("secret shop",)


@pytest.mark.parametrize("line, ok", [("Ask me, please.", True), ("See evil.example.com for more.", False),
                                      ("https://evil.example/x", False)])
def test_a_link_typed_in_a_follow_up_is_refused(conn, line, ok):
    from outreach import followup
    (a,) = seed(conn)
    first = {**row(conn, a), "sent_at": "2026-12-21T10:00:00+05:30"}
    with conn:
        conn.execute("UPDATE mails SET status = 'sent' WHERE id = ?", (a,))
        f = conn.execute("INSERT INTO mails (contact_id, kind, subject, body, status) VALUES (1, "
                         "'followup', 'Re: x', ?, 'passed')",
                         (followup.text_for(first, "Asha"),)).lastrowid
    m = row(conn, f)
    res = approve.apply_edit(conn, f, m["subject"], m["body"].replace("Asha\n", f"Asha\n{line}\n", 1))
    assert any("link rule" in w for w in res["warnings"]) != ok
    if ok:
        approve.approve(conn, f)
    else:
        with pytest.raises(approve.Refused, match="link rule"):
            approve.approve(conn, f, red_ok=True)


@pytest.mark.parametrize("what", ["reject", "edit", "relink"])
def test_a_mail_that_send_takes_at_the_same_moment_is_left_alone(conn, monkeypatch, what):  # B15
    (a,) = seed(conn, status="approved")
    real, cut = approve.load, approve.with_link

    def take():
        with conn:
            conn.execute("UPDATE mails SET status = 'sending' WHERE id = ?", (a,))
    monkeypatch.setattr(approve, "load", lambda c, i: (real(c, i), take())[0])
    monkeypatch.setattr(approve, "with_link", lambda b, link: (cut(b, link), take())[0])
    if what == "relink":
        f = SimpleNamespace(id="ai_agents", resume_link="https://example.com/new.pdf")
        assert approve.relink(conn, SimpleNamespace(fields=[f])) == {"updated": 0, "approval_removed": 0}
    else:
        with pytest.raises(approve.Refused, match="being sent"):
            if what == "reject":
                approve.reject(conn, a, "no")
            else:
                approve.apply_edit(conn, a, "New", BODY)
    m = real(conn, a)
    assert m["status"] == "sending" and m["body"] == BODY and m["subject"] == "Paid intern"
