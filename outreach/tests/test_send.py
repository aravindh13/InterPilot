"""Phase 7: send.py guards, with a fake clock, a fake Gmail and no network."""

import re
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from outreach import approve, db, mark, send
from outreach.clean import make_rules
from outreach.config import Settings
from outreach.log import LOCAL
from outreach.tests.fakes import BODY, FakeGmail, seed

MONDAY = datetime(2026, 12, 21, 10, 0, tzinfo=LOCAL)
RULES = make_rules(["Chennai"], [], [])


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "t.db")
    db.init_db(c)
    return c


def go(conn, tmp_path, gmail=None, at=MONDAY, mode="review", settings=None, sleeps=None,
       rules=RULES, **kw):
    s = settings or Settings(mode=mode)
    get = s if callable(s) else lambda: s
    return send.run(conn, get, gmail, rules=rules, clock=lambda: at, out_dir=tmp_path,
                    sleep=(sleeps.append if sleeps is not None else lambda _: None),
                    rng=lambda a, b: a, **{"sent_log": tmp_path / "sent_log.csv",
                                           "real_db": tmp_path / "t.db", "setup": dict, **kw})


def status(conn, mid):
    return conn.execute("SELECT status FROM mails WHERE id = ?", (mid,)).fetchone()[0]


def sent_rows(conn, n, when="2026-12-18T10:00:00+05:30"):
    for mid in seed(conn, n, status="approved"):
        with conn:
            conn.execute("UPDATE mails SET status = 'sent', sent_at = ? WHERE id = ?", (when, mid))


def test_sends_approved_mails_with_a_gap(conn, tmp_path):
    ids, gmail, sleeps = seed(conn, 2, status="approved"), FakeGmail(), []
    rep = go(conn, tmp_path, gmail, sleeps=sleeps)
    assert rep.sent == ids and len(gmail.sent) == 2 and sleeps == [300]
    assert [status(conn, i) for i in ids] == ["sent", "sent"]
    assert not (tmp_path / "send.lock").exists()


def test_dry_run_sends_and_changes_nothing(conn, tmp_path):
    (mid,), gmail = seed(conn, status="approved"), FakeGmail()
    saturday = MONDAY - timedelta(days=2)
    rep = go(conn, tmp_path, gmail, at=saturday, mode="dry-run")
    assert gmail.calls == 0 and status(conn, mid) == "approved"
    text = rep.outbox[0].read_text(encoding="utf-8")
    assert "NOT sent" in text and BODY in text and "not Monday to Friday" in text


def test_passed_mail_is_never_sent(conn, tmp_path):
    (mid,), gmail = seed(conn), FakeGmail()
    go(conn, tmp_path, gmail)
    assert gmail.calls == 0 and status(conn, mid) == "passed"


@pytest.mark.parametrize("at, word", [
    (MONDAY - timedelta(days=2), "time"), (MONDAY - timedelta(days=1), "time"),
    (MONDAY.replace(hour=9, minute=29), "time"), (MONDAY.replace(hour=11, minute=30), "time")])
def test_weekend_and_wrong_time(conn, tmp_path, at, word):
    seed(conn, status="approved")
    gmail = FakeGmail()
    assert go(conn, tmp_path, gmail, at=at).stopped.startswith(word) and gmail.calls == 0


def test_pause_from_env_and_from_flag(conn, tmp_path):
    seed(conn, status="approved")
    gmail = FakeGmail()
    assert go(conn, tmp_path, gmail, settings=Settings(mode="review", pause=True)
              ).stopped.startswith("pause")
    send.set_pause(conn, "test")
    assert go(conn, tmp_path, gmail).stopped == "pause: test" and gmail.calls == 0
    send.clear_pause(conn)
    go(conn, tmp_path, gmail)
    assert gmail.calls == 1


def test_pause_in_the_middle_of_a_run(conn, tmp_path):
    ids = seed(conn, 3, status="approved")
    gmail = FakeGmail(on_send=lambda n: send.set_pause(conn, "stop now"))
    rep = go(conn, tmp_path, gmail)
    assert gmail.calls == 1 and rep.stopped == "pause: stop now"
    assert [status(conn, i) for i in ids] == ["sent", "approved", "approved"]


def test_bounce_rate_pauses(conn, tmp_path):
    sent_rows(conn, 10)
    with conn:
        conn.execute("INSERT INTO events (company_id, type) VALUES (1, 'bounce')")
    seed(conn, status="approved")
    gmail = FakeGmail()
    assert go(conn, tmp_path, gmail).stopped.startswith("bounce") and gmail.calls == 0
    assert send.pause_reason(conn, Settings())


def test_fifty_sent_and_no_reply_pauses(conn, tmp_path):
    sent_rows(conn, 50, "2026-10-01T10:00:00+05:30")
    seed(conn, status="approved")
    gmail = FakeGmail()
    assert go(conn, tmp_path, gmail).stopped.startswith("no_replies") and gmail.calls == 0
    assert send.pause_reason(conn, Settings())


def test_daily_limit_survives_a_restart(conn, tmp_path):
    ids, gmail = seed(conn, 7, status="approved"), FakeGmail()
    go(conn, tmp_path, gmail)
    assert gmail.calls == 5                       # week 1
    again = db.connect(tmp_path / "t.db")         # a new program on the same file
    assert go(again, tmp_path, gmail).stopped.startswith("daily_limit") and gmail.calls == 5
    go(again, tmp_path, gmail, at=MONDAY + timedelta(days=1))
    assert gmail.calls == 7 and status(conn, ids[-1]) == "sent"


def test_ramp_and_cap(conn):
    s = Settings(daily_new_limit=25)
    assert send.daily_limit(conn, s, MONDAY) == 5
    sent_rows(conn, 1, "2026-12-14T10:00:00+05:30")
    assert send.daily_limit(conn, s, MONDAY) == 10
    assert send.daily_limit(conn, s, MONDAY + timedelta(days=7)) == 15
    assert send.daily_limit(conn, s, MONDAY + timedelta(days=700)) == 15 <= send.MAX_PER_DAY


def test_crash_while_sending_is_stuck_and_never_resent(conn, tmp_path):
    (mid,) = seed(conn, status="approved")

    class Crash(BaseException):
        pass

    gmail = FakeGmail(fail={1: Crash()})
    with pytest.raises(Crash):
        go(conn, tmp_path, gmail)
    assert status(conn, mid) == "sending" and not (tmp_path / "send.lock").exists()
    assert go(conn, tmp_path, gmail).stuck == [mid]
    assert status(conn, mid) == "stuck" and gmail.calls == 1


@pytest.mark.parametrize("error, after, paused", [
    (send.GmailError(429), "approved", False), (send.GmailError(500), "stuck", True),
    (TimeoutError(), "stuck", True)])
def test_gmail_errors(conn, tmp_path, error, after, paused):
    ids = seed(conn, 2, status="approved")
    gmail = FakeGmail(fail={1: error})
    go(conn, tmp_path, gmail)
    assert gmail.calls == 1 and [status(conn, i) for i in ids] == [after, "approved"]
    assert bool(send.pause_reason(conn, Settings())) is paused


def test_two_senders_at_once(conn, tmp_path):
    seed(conn, status="approved")
    second = []
    other = FakeGmail()
    gmail = FakeGmail(on_send=lambda n: second.append(
        go(db.connect(tmp_path / "t.db"), tmp_path, other)))
    go(conn, tmp_path, gmail)
    assert "another send" in second[0].stopped and other.calls == 0 and len(gmail.sent) == 1


def test_claim_works_once_and_old_lock_is_replaced(conn, tmp_path):
    (mid,) = seed(conn, status="approved")
    m = approve.load(conn, mid)
    assert send.claim(conn, m, MONDAY) and not send.claim(conn, m, MONDAY)
    lock = tmp_path / "send.lock"
    assert db.acquire_lock(lock, MONDAY) and not db.acquire_lock(lock, MONDAY)
    assert db.acquire_lock(lock, MONDAY + timedelta(hours=4))


def test_text_changed_after_approval(conn, tmp_path):
    (mid,), gmail = seed(conn, status="approved"), FakeGmail()
    with conn:
        conn.execute("UPDATE mails SET body = body || ' x' WHERE id = ?", (mid,))
    rep = go(conn, tmp_path, gmail)
    assert gmail.calls == 0 and "changed" in rep.skipped[mid] and status(conn, mid) == "passed"


def test_reply_before_sending(conn, tmp_path):
    (mid,), gmail = seed(conn, status="approved"), FakeGmail()
    with conn:
        conn.execute("INSERT INTO events (company_id, type) VALUES (1, 'reply')")
    go(conn, tmp_path, gmail)
    assert gmail.calls == 0 and status(conn, mid) == "cancelled"


def test_mark_before_sending_cancels(conn, tmp_path):
    (mid,) = seed(conn, status="approved")
    assert mark.mark(conn, "no", 1)["cancelled"] == 1 and status(conn, mid) == "cancelled"


def test_do_not_contact_old_version_and_contacted_before(conn, tmp_path):
    ids, gmail = seed(conn, 2, status="approved"), FakeGmail()
    rep = go(conn, tmp_path, gmail, rules=make_rules(["Chennai"], ["Co1"], []), version="v2")
    assert gmail.calls == 0 and len(rep.skipped) == 2
    ids = seed(conn, status="approved")
    rules = make_rules(["Chennai"], [], [{"company": "Co3", "domain": ""}])
    assert "do not contact" in go(conn, tmp_path, gmail, rules=rules).skipped[ids[0]]


def test_only_send_py_can_send():
    bad = re.compile(r"status\s*=\s*'(sending|sent)'|\.send\(to=|smtplib|googleapiclient")
    root = Path(send.__file__).parent
    # the one allowed line: mark.py, after a person looked in Gmail, stuck -> sent
    allowed = "UPDATE mails SET status = 'sent' WHERE id = ? AND status = 'stuck'"
    hits = [p.name for p in root.glob("*.py")
            if p.name != "send.py"
            and bad.search(p.read_text(encoding="utf-8").replace(allowed, ""))]
    assert hits == []


def test_nothing_but_send_and_gmail_touch_gmail_or_google_login():
    bad = re.compile(r"outreach\.gmail\b|from outreach import[^\n]*\bgmail\b|google_auth_oauthlib"
                     r"|google\.auth|google\.oauth2")
    root = Path(send.__file__).parent
    allowed = ("send.py", "gmail.py", "gmail_read.py", "google_login.py")   # read-only / login
    hits = [p.name for p in root.glob("*.py") if p.name not in allowed
            and bad.search(p.read_text(encoding="utf-8"))]
    assert hits == []
    # the send client (gmail.py) is imported by send.py only, not even by the read-only files
    only = re.compile(r"outreach\.gmail\b|from outreach import[^\n]*\bgmail\b")
    assert [p.name for p in root.glob("*.py") if p.name not in ("send.py", "gmail.py")
            and only.search(p.read_text(encoding="utf-8"))] == []


# ---- --test-to-self

PROFILE = {"name": "Asha", "code_only": {"email": "me@gmail.example", "phone": "9999922222"}}
STRATEGY = SimpleNamespace(fields=[SimpleNamespace(resume_link="https://example.com/cv.pdf")])


@pytest.mark.parametrize("mode,pause", [("dry-run", False), ("review", False)])
def test_test_mail_goes_to_my_address_only_in_any_mode(mode, pause):
    gmail = FakeGmail()
    out = send.send_test_mail(Settings(mode=mode, pause=pause), PROFILE, STRATEGY, gmail)
    assert gmail.sent == ["me@gmail.example"] and "me@gmail.example" in out
    from outreach import write
    body = write.assemble(send.TEST_TEXT, STRATEGY.fields[0], PROFILE)[0]
    assert body.endswith("Asha\n9999922222") and "My resume: https://example.com/cv.pdf" in body
    assert write.OPT_OUT in body


def test_test_mail_refuses_when_paused_or_no_email():
    gmail = FakeGmail()
    assert "PAUSE" in send.send_test_mail(Settings(pause=True), PROFILE, STRATEGY, gmail)
    assert "no email" in send.send_test_mail(Settings(), {"name": "A"}, STRATEGY, gmail)
    assert gmail.calls == 0


def test_test_to_self_never_opens_the_database(monkeypatch, capsys):
    from outreach import config, gmail as real_gmail, strategy
    gmail = FakeGmail()
    gmail.subjects = []
    orig = gmail.send
    gmail.send = lambda **kw: gmail.subjects.append(kw["subject"]) or orig(**kw)
    monkeypatch.setattr(config, "load_settings", lambda: Settings(mode="dry-run"))
    monkeypatch.setattr(config, "load_profile", lambda *a: PROFILE)
    monkeypatch.setattr(strategy, "load_strategy", lambda *a: STRATEGY)
    monkeypatch.setattr(real_gmail, "connect", lambda settings, login=False: gmail if login else 1 / 0)

    def no_db(*a, **k):
        raise AssertionError("the database was opened")
    monkeypatch.setattr(db, "connect", no_db)
    send.main(["--test-to-self"])
    assert gmail.subjects == ["InternPilot test"] and "test mail sent" in capsys.readouterr().out


# ---- one database, sent log, stuck mails, mode gate

def test_other_database_refused_except_in_dry_run(conn, tmp_path):
    (mid,), gmail = seed(conn, status="approved"), FakeGmail()
    rep = go(conn, tmp_path, gmail, real_db=tmp_path / "other.db")
    assert "not the real database" in rep.stopped and gmail.calls == 0
    assert status(conn, mid) == "approved"
    rep = go(conn, tmp_path, gmail, mode="dry-run", real_db=tmp_path / "other.db")
    assert rep.stopped is None and len(rep.outbox) == 1


def test_log_line_is_written_before_gmail_and_updated_after(conn, tmp_path):
    (mid,), seen = seed(conn, status="approved"), []
    log = tmp_path / "sent_log.csv"
    gmail = FakeGmail(on_send=lambda n: seen.append(send.read_log(log)[0]["result"]))
    go(conn, tmp_path, gmail)
    assert seen == ["sending"]
    (row,) = send.read_log(log)
    assert row["result"] == "sent" and row["mail_id"] == str(mid)
    assert row["email_hash"] == send.email_hash("A@co1.example") and "@" not in str(row)


def test_log_blocks_same_email_and_same_domain_on_a_fresh_database(conn, tmp_path):
    (a, b), gmail = seed(conn, 2, status="approved"), FakeGmail()
    log = tmp_path / "sent_log.csv"
    base = {"time": "t", "company": "X", "domain": "", "mail_id": "99", "result": "sent"}
    send.log_line(log, {**base, "email_hash": send.email_hash("a@co1.example"),
                        "domain": "other.example"})
    send.log_line(log, {**base, "email_hash": "zz", "domain": "co2.example"})
    rep = go(conn, tmp_path, gmail)
    assert gmail.calls == 0 and set(rep.skipped) == {a, b}
    assert "sent log" in rep.skipped[a] and "sent log" in rep.skipped[b]
    assert status(conn, a) == "approved"


def test_not_sent_log_line_does_not_block(conn, tmp_path):
    (mid,), gmail = seed(conn, status="approved"), FakeGmail()
    send.log_line(tmp_path / "sent_log.csv", {
        "time": "t", "company": "X", "domain": "co1.example", "mail_id": "9",
        "email_hash": send.email_hash("a@co1.example"), "result": "not-sent"})
    assert go(conn, tmp_path, gmail).sent == [mid]


def test_unreadable_or_unwritable_log_stops_before_gmail(conn, tmp_path):
    (mid,), gmail = seed(conn, status="approved"), FakeGmail()
    (tmp_path / "sent_log.csv").write_text("wrong,columns\n", encoding="utf-8")
    rep = go(conn, tmp_path, gmail)
    assert "cannot be read" in rep.stopped and gmail.calls == 0
    (tmp_path / "sent_log.csv").unlink()
    (tmp_path / "dir").mkdir()
    rep = go(conn, tmp_path, gmail, sent_log=tmp_path / "dir")      # a folder cannot be written
    assert gmail.calls == 0 and rep.stopped and status(conn, mid) == "approved"


def test_gmail_failure_updates_log_result(conn, tmp_path):
    (a,), log = seed(conn, status="approved"), tmp_path / "sent_log.csv"
    go(conn, tmp_path, FakeGmail(fail={1: send.GmailError(500)}))
    assert send.read_log(log)[0]["result"] == "stuck"
    send.clear_pause(conn)
    (c,) = seed(conn, status="approved")
    go(conn, tmp_path, FakeGmail(fail={1: send.GmailError(429)}), at=MONDAY + timedelta(days=1))
    assert send.read_log(log)[-1]["result"] == "not-sent" and status(conn, c) == "approved"


def test_mark_was_sent_and_not_sent(conn, tmp_path):
    a, b = seed(conn, 2, status="approved")
    log = tmp_path / "sent_log.csv"
    go(conn, tmp_path, FakeGmail(fail={1: send.GmailError(500)}))
    assert status(conn, a) == "stuck"
    with pytest.raises(ValueError):
        mark.resolve(conn, b, True, log)             # not stuck
    assert mark.resolve(conn, a, False, log) == "not-sent"
    row = conn.execute("SELECT status, approved_hash FROM mails WHERE id = ?", (a,)).fetchone()
    assert (row[0], row[1]) == ("passed", None)
    assert send.read_log(log)[0]["result"] == "not-sent"
    send.clear_pause(conn)
    go(conn, tmp_path, FakeGmail(fail={1: send.GmailError(500)}), at=MONDAY + timedelta(days=1))
    assert status(conn, b) == "stuck"
    assert mark.resolve(conn, b, True, log) == "sent" and status(conn, b) == "sent"
    assert send.read_log(log)[-1]["result"] == "sent"


@pytest.mark.parametrize("sent, after, blocks", [(True, "sent", True), (False, "passed", False)])
def test_a_crash_before_the_log_line_can_be_settled(conn, tmp_path, sent, after, blocks):   # B4
    (mid,), log = seed(conn, status="approved"), tmp_path / "sent_log.csv"
    assert send.claim(conn, approve.load(conn, mid), MONDAY)       # died right after this
    (tmp_path / "send.lock").write_text(str(send.datetime.now(LOCAL).timestamp()))
    with pytest.raises(ValueError, match="a send is running"):
        mark.resolve(conn, mid, sent, log)
    (tmp_path / "send.lock").unlink()
    assert mark.resolve(conn, mid, sent, log) == ("sent" if sent else "not-sent")
    assert status(conn, mid) == after and not (tmp_path / "send.lock").exists()
    (row,) = send.read_log(log)
    assert (row["mail_id"], row["result"]) == (str(mid), "sent" if sent else "not-sent")
    assert row["time"].startswith(MONDAY.date().isoformat())
    assert bool(send.log_problem([row], approve.load(conn, mid))) == blocks


def test_not_sent_is_cancelled_when_the_company_already_wrote_back(conn, tmp_path):        # B35
    (mid,) = seed(conn, status="approved")
    go(conn, tmp_path, FakeGmail(fail={1: send.GmailError(500)}))
    mark.mark(conn, "reply", 1)
    assert "already wrote back" in mark.resolve(conn, mid, False, tmp_path / "sent_log.csv")
    assert status(conn, mid) == "cancelled"


def test_mode_gate(conn):
    assert approve.mode_problem(conn, "review") is None
    assert "0 of 20" in approve.mode_problem(conn, "semi")
    sent_rows(conn, 20)
    assert approve.mode_problem(conn, "semi") is None
    assert "20 of 50" in approve.mode_problem(conn, "auto")
    with conn:
        conn.execute("UPDATE mails SET fixed_by_hand = 1 WHERE id <= 3")
    assert "3 of the first 20" in approve.mode_problem(conn, "semi")
    with conn:
        conn.execute("UPDATE mails SET fixed_by_hand = 0 WHERE id = 3")
    sent_rows(conn, 30)
    assert approve.mode_problem(conn, "auto") is None


def test_semi_mode_is_refused_by_run_and_auto_approve_until_earned(conn, tmp_path):
    (mid,), gmail = seed(conn, status="approved"), FakeGmail()
    rep = go(conn, tmp_path, gmail, mode="semi")
    assert "mode semi" in rep.stopped and gmail.calls == 0
    (pid,) = seed(conn, status="passed")
    assert approve.auto_approve(conn, "semi", "v1") == []


def test_one_wait_after_a_sent_mail_not_one_more_for_every_skipped_mail(conn, tmp_path):
    ids, gmail, sleeps = seed(conn, 4, status="approved"), FakeGmail(), []
    with conn:                                   # 2 and 3 changed after the approval: skipped
        conn.execute("UPDATE mails SET body = body || 'x' WHERE id IN (?, ?)", ids[1:3])
    rep = go(conn, tmp_path, gmail, sleeps=sleeps)
    assert rep.sent == [ids[0], ids[3]] and sorted(rep.skipped) == ids[1:3]
    assert sleeps == [300]                       # never less than one gap between two sent mails


def test_a_long_send_keeps_its_lock_fresh(conn, tmp_path, monkeypatch):
    seed(conn, 2, status="approved")
    touched = []
    monkeypatch.setattr(send.db, "touch_lock", lambda p: touched.append(p.name))
    go(conn, tmp_path, FakeGmail())
    assert touched and set(touched) == {"send.lock"}


def test_dry_run_counts_the_limit_like_a_real_run(conn, tmp_path):                  # B23
    bad, good = seed(conn, 2, status="approved")
    with conn:                                      # changed after the approval: skipped
        conn.execute("UPDATE mails SET body = body || ' x' WHERE id = ?", (bad,))
    rep = go(conn, tmp_path, settings=Settings(mode="dry-run", daily_new_limit=1))
    texts = [p.read_text(encoding="utf-8") for p in rep.outbox]
    assert list(rep.skipped) == [bad] and not any("over today's limit" in t for t in texts)
