"""Phase 7: send.py guards, with a fake clock, a fake Gmail and no network."""

import re
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from outreach import approve, db, mark, send
from outreach.clean import make_rules
from outreach.config import Settings
from outreach.log import IST
from outreach.tests.fakes import BODY, FakeGmail, seed

MONDAY = datetime(2026, 12, 21, 10, 0, tzinfo=IST)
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
                    rng=lambda a, b: a, **kw)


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
    assert send.acquire(lock, MONDAY) and not send.acquire(lock, MONDAY)
    assert send.acquire(lock, MONDAY + timedelta(hours=4))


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
    hits = [p.name for p in root.glob("*.py")
            if p.name != "send.py" and bad.search(p.read_text(encoding="utf-8"))]
    assert hits == []
