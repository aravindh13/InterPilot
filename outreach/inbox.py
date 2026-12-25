"""inbox.py: read replies and bounces, then make the follow-ups that are due.

    python -m outreach.inbox        # safe to run again and again

READ-ONLY toward Gmail (outreach/gmail_read.py: scope gmail.readonly, headers only). Nothing here
sends, and the text of a reply is never fetched or saved: only the type, the date and the thread
go into `events` (through mark.mark, so the same rules apply as for a hand mark: the company's
unsent mails are cancelled, a bounce rate over 5% sets the pause).

Which messages are read: the threads of mails we sent (mails.thread_id), and mail from
mailer-daemon / postmaster whose failed address is one we sent to. A message in our thread that
has no SENT or DRAFT label (a draft is yours too) and is not from mailer-daemon is a reply; one from mailer-daemon is a bounce.
"""

import argparse
import re
import sqlite3
from datetime import date, datetime, timedelta, timezone

from outreach import db, followup, mark
from outreach.gmail_read import ReadError

_DAEMON = re.compile(r"mailer-daemon|postmaster", re.I)


def _at(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _last(conn: sqlite3.Connection, company_id: int, kind: str) -> str | None:
    return conn.execute("SELECT MAX(at) FROM events WHERE company_id = ? AND type = ?",
                        (company_id, kind)).fetchone()[0]


def run(conn: sqlite3.Connection, reader) -> dict:
    """Reads, records, returns {"threads", "replies", "bounces", "paused"}. A Gmail failure raises
    (ReadError, NoLogin): what was already recorded stays, and the caller must not send follow-ups."""
    out = {"threads": 0, "replies": [], "bounces": [], "paused": None}

    def record(kind: str, company_id: int, company: str, thread: str | None, ms: int) -> None:
        last = _last(conn, company_id, kind)
        if last and (kind != "reply" or _at(ms) <= last):       # a newer reply counts as news
            return
        res = mark.mark(conn, kind, company_id, f"thread {thread}" if thread else "", _at(ms))
        if last:                # shown again, unless you said "I answered" after it came
            with conn:
                conn.execute("DELETE FROM flags WHERE name = ? AND COALESCE(why, '') < ?",
                             (f"answered:{company_id}", f"answered {_at(ms)}"))
        out["replies" if kind == "reply" else "bounces"].append(company)
        out["paused"] = res["paused"] or out["paused"]

    sent = [dict(r) for r in conn.execute(
        "SELECT m.id, m.gmail_id, m.thread_id, m.sent_at, k.email, c.id AS company_id, "
        "c.name AS company FROM mails m JOIN contacts k ON k.id = m.contact_id "
        "JOIN companies c ON c.id = k.company_id WHERE m.status = ? AND m.sent_at "
        "IS NOT NULL ORDER BY m.id", ("sent",))]
    if not sent:
        return out
    threads: dict[str, list[dict]] = {}
    for m in sent:
        if m["thread_id"]:          # none: you marked it "It was sent"; a bounce names its address
            threads.setdefault(m["thread_id"], []).append(m)
    for tid, mails in threads.items():
        c = mails[0]
        try:
            msgs = reader.thread(tid)
        except ReadError as e:
            if e.status == 404:      # you deleted the thread: nothing to read
                continue
            raise
        out["threads"] += 1
        for msg in msgs:
            for m in mails:
                if msg["id"] == m["gmail_id"] and msg["message_id"]:
                    with conn:
                        conn.execute("UPDATE mails SET message_id = ? WHERE id = ?",
                                     (msg["message_id"], m["id"]))
        theirs = [x for x in msgs if not {"SENT", "DRAFT"} & set(x["labels"])]
        replies = [x for x in theirs if not _DAEMON.search(x["from"])]
        bounces = [x for x in theirs if _DAEMON.search(x["from"])]
        if replies:
            record("reply", c["company_id"], c["company"], tid, max(x["ms"] for x in replies))
        if bounces:
            record("bounce", c["company_id"], c["company"], tid, bounces[0]["ms"])
    # bounces that did not land in our thread: matched only by the address we sent to
    by_email = {m["email"].strip().lower(): m for m in sent}
    first_day = min(date.fromisoformat(m["sent_at"][:10]) for m in sent) - timedelta(days=1)
    for b in reader.bounces(first_day):
        for addr in b["failed"]:
            if addr in by_email and b["thread_id"] not in threads:
                m = by_email[addr]
                record("bounce", m["company_id"], m["company"], b["thread_id"], b["ms"])
    return out


def morning(conn: sqlite3.Connection, settings, profile: dict, strategy, now: datetime,
            connect=None) -> list[str]:
    """For "Start my day": replies and bounces, then the follow-ups that are due. Never opens a
    browser. If the inbox cannot be read, no follow-up is made. Returns notes for the page."""
    from outreach import gmail_read
    from outreach.strategy import profile_version
    try:
        res = run(conn, (connect or gmail_read.connect_read)(settings))
    except gmail_read.Offline as e:
        return [f"Replies were not read and no follow-up was made: {e}."]
    except gmail_read.NoLogin:
        return ["Replies were not read: log in to the inbox once (Setup, Gmail). Until then no "
                "follow-up is made."]
    except Exception as e:      # no network, Google is down: the rest of the day still runs
        return [f"Replies could not be read ({type(e).__name__}), so no follow-up was made."]
    notes = [f"{name} wrote back: read it in Gmail and answer today" for name in res["replies"]]
    notes += [f"{name}: the mail bounced, nothing more goes there" for name in res["bounces"]]
    if res["paused"]:
        notes.append(f"Sending is paused: {res['paused']}")
    if settings.follow_ups:
        made = followup.create_due(conn, now, profile_version(profile, strategy),
                                   str(profile["name"]))
        if made:
            notes.append(f"{len(made)} follow-up{'s' if len(made) > 1 else ''} made for your review")
    return notes


def main(argv: list[str] | None = None) -> None:
    from outreach import gmail_read
    from outreach.config import ROOT, load_profile, load_settings
    from outreach.log import LOCAL, log
    from outreach.strategy import StrategyError, load_strategy, profile_version

    p = argparse.ArgumentParser(prog="python -m outreach.inbox")
    p.add_argument("--login", action="store_true", help="only log in (read-only); reads nothing")
    args = p.parse_args(argv)
    settings = load_settings()
    if args.login:
        try:
            gmail_read.connect_read(settings, login="again")
            print("logged in (read-only)")
        except gmail_read.NoLogin as e:
            print(f"stopped: {e}")
        return
    conn = db.connect(settings.db_path)
    db.init_db(conn)
    try:
        res = run(conn, gmail_read.connect_read(settings, login=True))
    except (gmail_read.NoLogin, ReadError) as e:
        print(f"stopped: {e}")
        return
    version, made = None, []
    try:
        profile = load_profile(ROOT / "private" / "profile.yaml")
        version = profile_version(profile, load_strategy(ROOT / "private" / "strategy.yaml",
                                                         profile))
        if settings.follow_ups:
            made = followup.create_due(conn, datetime.now(LOCAL), version, str(profile["name"]))
    except (StrategyError, FileNotFoundError, KeyError) as e:
        print(f"no follow-ups made: {type(e).__name__}: {e}")
    log("inbox", path=settings.log_path, threads=res["threads"], replies=len(res["replies"]),
        bounces=len(res["bounces"]), followups=len(made))
    print(f"read {res['threads']} threads: {len(res['replies'])} new replies, "
          f"{len(res['bounces'])} new bounces, {len(made)} follow-ups made (python -m "
          "outreach.approve to look at them)")
    for name in res["replies"]:
        print(f"  REPLY from {name}: read it in Gmail and answer today")
    for name in res["bounces"]:
        print(f"  BOUNCE: {name} (nothing more will be sent to it)")
    if res["paused"]:
        print(f"PAUSED: {res['paused']}")


if __name__ == "__main__":
    main()
