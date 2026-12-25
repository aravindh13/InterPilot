"""Phase 10A: inbox.py (read-only), follow-ups, status. Fake reader and fake Gmail, no network."""

import re
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from outreach import approve, db, followup, gmail_read, inbox, mark, send, status
from outreach.clean import make_rules
from outreach.config import Settings
from outreach.gmail_read import ReadError
from outreach.log import LOCAL
from outreach.tests.fakes import FakeGmail, seed

MON = datetime(2026, 12, 21, 10, 0, tzinfo=LOCAL)          # a Monday
RULES = make_rules(["Chennai"], [], [])


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "t.db")
    db.init_db(c)
    return c


def sent_mail(conn, n=1, sent=MON, thread="T"):
    """n sent first mails with a thread, a Gmail id, and (set by inbox) no Message-ID yet."""
    ids = seed(conn, n)
    for i, mid in enumerate(ids, 1):
        with conn:
            conn.execute("UPDATE mails SET status = 'sent', sent_at = ?, thread_id = ?, "
                         "gmail_id = ? WHERE id = ?",
                         (sent.isoformat(timespec="seconds"), f"{thread}{mid}", f"g{mid}", mid))
    return ids


def msg(id, labels=(), frm="boss@co1.example", ms=1_766_000_000_000, message_id=None, failed=(),
        thread_id=None):
    return {"id": id, "labels": list(labels), "from": frm, "ms": ms, "message_id": message_id,
            "failed": list(failed), "thread_id": thread_id}


class Reader:
    """Records every thread asked for. Answers from `threads`; a thread not in it is a 404."""

    def __init__(self, threads=None, bounces=None, fail=None):
        self.threads, self.found, self.fail, self.read = threads or {}, bounces or [], fail, []

    def thread(self, tid):
        self.read.append(tid)
        if self.fail:
            raise self.fail
        if tid not in self.threads:
            raise ReadError(404, "not found")
        return self.threads[tid]

    def bounces(self, after):
        return self.found


def ours(mid, rfc="<m1@mail.gmail.com>"):
    return msg(f"g{mid}", ["SENT"], "me@gmail.example", message_id=rfc)


def events(conn):
    return [dict(r) for r in conn.execute("SELECT type, company_id, at, note FROM events")]


# ---- reading

def test_a_reply_in_our_thread_is_saved_without_its_text_and_cancels_the_company(conn):
    (a,) = sent_mail(conn)
    with conn:       # an unsent follow-up of the company: a reply must stop it
        conn.execute("INSERT INTO mails (contact_id, kind, subject, body, status) VALUES "
                     "(1, 'followup', 'Re: x', 'b', 'passed')")
    r = Reader({f"T{a}": [ours(a), msg("r1", ["INBOX"], ms=1_766_100_000_000)]})
    out = inbox.run(conn, r)
    assert out["replies"] == ["Co1"] and r.read == [f"T{a}"]
    (e,) = events(conn)
    assert e["type"] == "reply" and e["company_id"] == 1 and e["note"] == f"thread T{a}"
    assert e["at"] == "2025-12-18 23:20:00"                      # the message's own date, UTC
    assert conn.execute("SELECT status FROM mails WHERE kind = 'followup'").fetchone()[0] == "cancelled"
    assert "boss@co1.example" not in str(events(conn))           # no sender, no text


def test_running_again_is_safe_and_saves_the_message_id_once(conn):
    (a,) = sent_mail(conn)
    r = Reader({f"T{a}": [ours(a), msg("r1")]})
    inbox.run(conn, r)
    again = inbox.run(conn, r)
    assert len(events(conn)) == 1 and again["replies"] == []
    assert conn.execute("SELECT message_id FROM mails WHERE id = ?", (a,)).fetchone()[0] \
        == "<m1@mail.gmail.com>"


def test_only_our_threads_are_read_and_a_deleted_thread_is_skipped(conn):
    a, b = sent_mail(conn, 2)
    conn.execute("INSERT INTO mails (contact_id, kind, subject, body, status) VALUES "
                 "(1, 'followup', 's', 'b', 'passed')")             # no thread: never read
    r = Reader({f"T{a}": [ours(a)]})                                 # T{b} is a 404
    out = inbox.run(conn, r)
    assert sorted(r.read) == sorted([f"T{a}", f"T{b}"]) and out["threads"] == 1
    assert events(conn) == []


def test_a_bounce_in_our_thread_or_for_our_address_closes_the_company(conn):
    a, b = sent_mail(conn, 2)
    daemon = "Mail Delivery Subsystem <mailer-daemon@googlemail.com>"
    r = Reader({f"T{a}": [ours(a), msg("d1", ["INBOX"], daemon)], f"T{b}": [ours(b)]},
               bounces=[msg("d2", [], daemon, failed=["a@co2.example"], thread_id="elsewhere"),
                        msg("d3", [], daemon, failed=["stranger@x.example"], thread_id="z")])
    out = inbox.run(conn, r)
    assert sorted(out["bounces"]) == ["Co1", "Co2"]
    assert {(e["type"], e["company_id"]) for e in events(conn)} == {("bounce", 1), ("bounce", 2)}
    assert send.rates(conn)["bounces"] == 2 and send.pause_reason(conn, Settings())  # 100% > 5%


def test_a_gmail_failure_raises_and_keeps_what_was_saved(conn):
    sent_mail(conn)
    with pytest.raises(ReadError):
        inbox.run(conn, Reader(fail=ReadError(500, "down")))
    assert events(conn) == []


def test_inbox_can_never_send():
    root = Path(inbox.__file__).parent
    bad = re.compile(r"\.post\(|messages/send|smtplib|\.send\(|\.delete\(|modify|outreach\.gmail\b"
                     r"|from outreach import[^\n]*\bgmail\b")
    for name in ("inbox.py", "gmail_read.py", "followup.py"):
        assert not bad.search((root / name).read_text(encoding="utf-8")), name
    assert gmail_read.SCOPES == ["https://www.googleapis.com/auth/gmail.readonly"]


def test_the_reader_only_makes_get_calls_and_asks_for_headers_not_text():
    class Session:                      # no post, delete or patch: any such call would crash
        def __init__(self):
            self.calls = []

        def get(self, url, params=None, timeout=None):
            self.calls.append((url, params))
            body = {"messages": [{"id": "m1"}]} if url.endswith("/messages") else {
                "id": "m1", "threadId": "t", "labelIds": ["INBOX"], "internalDate": "5",
                "payload": {"headers": [{"name": "From", "value": "x@y.example"},
                                        {"name": "X-Failed-Recipients", "value": "A@B.example"}]},
                "messages": []}
            return SimpleNamespace(status_code=200, json=lambda: body)
    s = Session()
    rd = gmail_read.Reader(s)
    rd.thread("t")
    (b,) = rd.bounces(date(2026, 12, 1))
    assert b["failed"] == ["a@b.example"] and b["ms"] == 5
    assert all(p.get("format", "metadata") == "metadata" for _, p in s.calls)
    assert "after:2026/12/01" in s.calls[1][1]["q"]


# ---- follow-ups

def test_working_days_across_weekends():
    fri, mon = date(2026, 12, 18), date(2026, 12, 21)
    assert followup.working_days(fri, mon) == 1
    assert followup.working_days(date(2026, 12, 21), date(2026, 12, 25)) == 4      # Mon -> Fri
    assert followup.working_days(fri, date(2026, 12, 24)) == 4                     # Fri -> Thu
    assert followup.working_days(date(2026, 12, 19), date(2026, 12, 20)) == 0      # Sat -> Sun


def make_due(conn, sent=MON):
    (a,) = sent_mail(conn, sent=sent)
    inbox.run(conn, Reader({f"T{a}": [ours(a)]}))
    return a


def test_follow_up_is_due_on_the_4th_working_day_not_before(conn):
    make_due(conn)
    assert followup.create_due(conn, MON + timedelta(days=3), "v1", "Asha Rao") == []  # Thursday: 3
    (fid,) = followup.create_due(conn, MON + timedelta(days=4), "v1", "Asha Rao")      # Friday: 4
    f = conn.execute("SELECT * FROM mails WHERE id = ?", (fid,)).fetchone()
    assert f["kind"] == "followup" and f["status"] == "passed" and f["subject"] == "Re: Paid intern"
    assert f["thread_id"] == "T1" and f["profile_version"] == "v1"
    assert f["body"].startswith("Hi Anu,\n\nJust following up on my note below. I'd still love to "
                                "hear if a paid internship could work. If not, no problem at all."
                                "\n\nAsha Rao\n\nOn 21 Dec 2026 I wrote:\n> ")


def test_follow_up_after_a_weekend(conn):
    make_due(conn, sent=MON + timedelta(days=4))                                # sent Friday 25th
    assert followup.create_due(conn, MON + timedelta(days=8), "v1", "Asha Rao") == []  # Tue 29: 2 days
    assert len(followup.create_due(conn, MON + timedelta(days=10), "v1", "Asha Rao")) == 1  # Thu 31: 4 days


def test_no_second_follow_up_even_if_the_first_was_rejected(conn):
    make_due(conn)
    (fid,) = followup.create_due(conn, MON + timedelta(days=7), "v1", "Asha Rao")
    approve.reject(conn, fid, "no")
    assert followup.create_due(conn, MON + timedelta(days=14), "v1", "Asha Rao") == []
    assert conn.execute("SELECT COUNT(*) FROM mails WHERE kind = 'followup'").fetchone()[0] == 1


def test_a_reply_or_a_bounce_stops_the_follow_up(conn):
    a = make_due(conn)
    inbox.run(conn, Reader({f"T{a}": [ours(a), msg("r1")]}))
    assert followup.create_due(conn, MON + timedelta(days=7), "v1", "Asha Rao") == []


def test_no_follow_up_without_the_first_mails_message_id(conn):
    sent_mail(conn)                                                              # inbox not read
    assert followup.create_due(conn, MON + timedelta(days=7), "v1", "Asha Rao") == []
    assert len(followup.due(conn, MON + timedelta(days=7), need_id=False)) == 1


# ---- sending follow-ups: through approve and send, inbox first

def go(conn, tmp_path, gmail, inbox_check, at=None):
    at = at or MON + timedelta(days=11)            # Thursday 10:00
    return send.run(conn, lambda: Settings(mode="review"), gmail, rules=RULES,
                    clock=lambda: at, out_dir=tmp_path, sleep=lambda _: None,
                    rng=lambda a, b: a, sent_log=tmp_path / "log.csv", real_db=tmp_path / "t.db",
                    inbox_check=inbox_check, version="v1", setup=dict)


def ready_followup(conn):
    make_due(conn)
    (fid,) = followup.create_due(conn, MON + timedelta(days=7), "v1", "Asha Rao")
    with conn:
        conn.execute("UPDATE mails SET status = 'approved', approved_hash = ? WHERE id = ?",
                     (db.text_hash(*conn.execute("SELECT subject, body FROM mails WHERE id = ?",
                                                 (fid,)).fetchone(), "a@co1.example"), fid))
    return fid


def log_first_mail(tmp_path):
    send.log_line(tmp_path / "log.csv", {"time": "t", "company": "Co1", "domain": "co1.example",
                                         "email_hash": send.email_hash("a@co1.example"),
                                         "mail_id": "1", "result": "sent"})


def test_follow_up_is_sent_in_the_same_thread_after_the_inbox_was_read(conn, tmp_path):
    fid = ready_followup(conn)
    log_first_mail(tmp_path)
    gmail, order = FakeGmail(on_send=lambda n: order.append("send")), []
    rep = go(conn, tmp_path, gmail, lambda c: order.append("inbox"))
    assert order == ["inbox", "send"] and rep.sent == [fid]
    assert gmail.last["thread_id"] == "T1" and gmail.last["in_reply_to"] == "<m1@mail.gmail.com>"
    assert gmail.last["subject"] == "Re: Paid intern"


def test_a_reply_found_just_before_sending_stops_the_follow_up(conn, tmp_path):
    fid = ready_followup(conn)
    log_first_mail(tmp_path)
    gmail = FakeGmail()
    rep = go(conn, tmp_path, gmail, lambda c: mark.mark(conn, "reply", 1, "thread T1"))
    assert gmail.calls == 0 and rep.sent == []
    assert conn.execute("SELECT status FROM mails WHERE id = ?", (fid,)).fetchone()[0] == "cancelled"


@pytest.mark.parametrize("check", ["none", "fails"])
def test_no_follow_up_when_the_inbox_cannot_be_read_but_new_mails_still_go(conn, tmp_path, check):
    fid = ready_followup(conn)
    log_first_mail(tmp_path)
    (new,) = seed(conn, status="approved")
    gmail = FakeGmail()

    def boom(c):
        raise ReadError(500, "down")
    rep = go(conn, tmp_path, gmail, None if check == "none" else boom)
    assert rep.sent == [new] and gmail.calls == 1                  # the new mail went, first
    assert "follow-up not sent: the inbox could not be read" in rep.skipped[fid]
    assert conn.execute("SELECT status FROM mails WHERE id = ?", (fid,)).fetchone()[0] == "approved"


def test_new_mails_go_before_follow_ups_and_all_share_the_daily_limit(conn, tmp_path):
    fid = ready_followup(conn)
    log_first_mail(tmp_path)
    new = seed(conn, 5, status="approved", score=1)    # a low score still goes before a follow-up
    gmail = FakeGmail()
    rep = go(conn, tmp_path, gmail, lambda c: None)
    assert rep.sent == new and gmail.calls == 5 and fid not in rep.sent   # limit 5 is used up
    assert rep.stopped.startswith("daily_limit")


def test_a_follow_up_does_not_count_as_a_new_mail_in_the_rates(conn):
    (a,) = sent_mail(conn)
    with conn:
        conn.execute("INSERT INTO mails (contact_id, kind, subject, body, status) VALUES "
                     "(1, 'followup', 's', 'b', 'sent')")
    assert send.rates(conn)["sent"] == 1


# ---- status

def test_status_shows_replies_bounces_follow_ups_and_reply_today(conn):
    a = make_due(conn)
    inbox.run(conn, Reader({f"T{a}": [ours(a), msg("r1", ms=1_766_100_000_000)]}))
    (b,) = sent_mail(conn, thread="U")
    inbox.run(conn, Reader({f"U{b}": [ours(b)]}))
    rep = status.report(conn, Settings(mode="review"), MON + timedelta(days=7))
    assert [x["company"] for x in rep["reply_today"]] == ["Co1"]
    assert rep["followups"] == {"due": 1, "waiting": 0, "sent": 0}
    text = status.render(rep)
    assert "REPLY TODAY" in text and "Co1" in text and "1 due" in text
    assert any("REPLY TODAY: Co1" in t and "mark answered 1" in t for t in rep["next"])
    mark.answered(conn, 1)
    assert status.report(conn, Settings(mode="review"), MON)["reply_today"] == []


def test_answered_needs_a_reply(conn):
    sent_mail(conn)
    with pytest.raises(ValueError):
        mark.answered(conn, 1)


# ---- a follow-up goes the real way: made, approved with approve.approve, sent

def test_a_follow_up_can_be_approved_and_sent_even_after_a_profile_change(conn, tmp_path):
    a = make_due(conn)
    with conn:
        conn.execute("UPDATE mails SET profile_version = 'old' WHERE id = ?", (a,))
    (fid,) = followup.create_due(conn, MON + timedelta(days=7), "old", "Asha Rao")
    assert "\n> My resume: https://" in approve.load(conn, fid)["body"]      # only quoted
    assert status.report(conn, Settings(mode="review"), MON, "v1")["stale"] == 0
    approve.approve(conn, fid, "v1")                                         # v1 = today's profile
    log_first_mail(tmp_path)
    gmail = FakeGmail()
    rep = go(conn, tmp_path, gmail, lambda c: None)
    assert rep.sent == [fid] and gmail.calls == 1


def test_a_first_mail_still_needs_its_resume_link_and_todays_profile(conn):
    a, b = seed(conn, 2)
    with conn:
        conn.execute("UPDATE mails SET profile_version = 'old' WHERE id = ?", (a,))
        conn.execute("UPDATE mails SET body = replace(body, 'My resume: ', '> My resume: '), "
                     "profile_version = 'v1' WHERE id = ?", (b,))
    with pytest.raises(approve.Refused, match="older resume"):
        approve.approve(conn, a, "v1")
    with pytest.raises(approve.Refused, match="resume link is missing"):
        approve.approve(conn, b, "v1")
    assert status.report(conn, Settings(mode="review"), MON, "v1")["stale"] == 1


def test_my_own_draft_in_the_thread_is_not_a_reply(conn):
    (a,) = sent_mail(conn)
    draft = msg("d1", ["DRAFT"], "me@gmail.example")
    assert inbox.run(conn, Reader({f"T{a}": [ours(a), draft]}))["replies"] == []
    assert events(conn) == []
    r = Reader({f"T{a}": [ours(a), msg("r1", ["INBOX"]), draft]})     # a real reply still counts
    assert inbox.run(conn, r)["replies"] == ["Co1"]


def test_a_bounce_of_a_mail_marked_was_sent_is_found_by_its_address(conn):          # B18
    (a,) = sent_mail(conn)
    with conn:
        conn.execute("UPDATE mails SET thread_id = NULL, gmail_id = NULL")
    out = inbox.run(conn, Reader(bounces=[msg("d", [], "mailer-daemon@googlemail.com",
                                              failed=["a@co1.example"], thread_id="x")]))
    assert out["bounces"] == ["Co1"] and [e["type"] for e in events(conn)] == ["bounce"]


def test_a_follow_up_due_during_a_pause_goes_out_once_after_it(conn, tmp_path):      # B2
    fid, gmail = ready_followup(conn), FakeGmail()
    log_first_mail(tmp_path)
    send.set_pause(conn, "holiday")
    assert "holiday" in go(conn, tmp_path, gmail, lambda c: None).stopped and gmail.calls == 0
    assert conn.execute("SELECT status FROM mails WHERE id = ?", (fid,)).fetchone()[0] == "approved"
    send.clear_pause(conn)
    later = MON + timedelta(days=14)
    assert go(conn, tmp_path, gmail, lambda c: None, at=later).sent == [fid]
    assert followup.create_due(conn, later + timedelta(days=30), "v1", "Asha Rao") == []
    go(conn, tmp_path, gmail, lambda c: None, at=later + timedelta(days=1))
    assert gmail.calls == 1


@pytest.mark.parametrize("settings, message_id, word", [
    (Settings(mode="dry-run", follow_ups=False), "<a@b>", "switched off"),
    (Settings(mode="dry-run"), None, "Message-ID")])
def test_dry_run_names_what_would_stop_a_follow_up(conn, tmp_path, settings, message_id, word):   # B23
    a = make_due(conn)
    with conn:
        conn.execute("UPDATE mails SET message_id = '<a@b>' WHERE id = ?", (a,))
    (fid,) = followup.create_due(conn, MON + timedelta(days=7), "v1", "Asha Rao")
    approve.approve(conn, fid, "v1")
    with conn:
        conn.execute("UPDATE mails SET message_id = ? WHERE id = ?", (message_id, a))
    rep = send.dry_run(conn, settings, MON + timedelta(days=7), RULES, "v1", tmp_path)
    assert word in rep.skipped[fid]


def test_a_newer_reply_is_shown_again_after_i_answered(conn):                       # B24
    (a,) = sent_mail(conn)
    hour, first = 3_600_000, 1_766_100_000_000
    later = int(datetime.now().timestamp() * 1000) + hour
    waiting = lambda: status.report(conn, Settings(mode="review"), MON)["reply_today"]  # noqa: E731
    one = [ours(a), msg("r1", ms=first)]
    inbox.run(conn, Reader({f"T{a}": one}))
    mark.answered(conn, 1)
    assert inbox.run(conn, Reader({f"T{a}": one}))["replies"] == [] and waiting() == []
    inbox.run(conn, Reader({f"T{a}": one + [msg("r2", ms=first + hour)]}))       # before you answered
    assert waiting() == []
    out = inbox.run(conn, Reader({f"T{a}": one + [msg("r3", ms=later)]}))
    assert out["replies"] == ["Co1"] and len(waiting()) == 1
    assert send.rates(conn)["replies"] == 1                                     # still one company


def test_the_day_of_a_reply_is_the_day_on_this_computer(conn):                      # B25
    sent_mail(conn)
    mark.mark(conn, "reply", 1, at="2026-12-21 20:00:00")                        # UTC: 01:30 in India
    rep = status.report(conn, Settings(mode="review"), MON)
    assert rep["reply_today"][0]["at"][:10] == "2026-12-22" and "2026-12-22" in status.render(rep)


def test_no_follow_up_is_due_when_they_are_switched_off(conn):                      # B26
    make_due(conn)
    at = MON + timedelta(days=7)
    due = lambda **kw: status.report(conn, Settings(**kw), at)["followups"]["due"]  # noqa: E731
    assert due() == 1 and due(follow_ups=False) == 0


def test_an_approved_follow_up_does_not_wait_for_you(conn):                                  # B37
    fid = ready_followup(conn)
    r = status.report(conn, Settings(mode="review"), MON + timedelta(days=7))
    assert r["followups"]["waiting"] == 0
    assert not any("follow-up mail(s) wait" in line for line in status.next_steps(r))
    with conn:
        conn.execute("UPDATE mails SET status = 'passed' WHERE id = ?", (fid,))
    r = status.report(conn, Settings(mode="review"), MON + timedelta(days=7))
    assert r["followups"]["waiting"] == 1
