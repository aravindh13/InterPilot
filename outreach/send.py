"""send.py: the ONLY file that may send a mail (CLAUDE.md rule 1, SYSTEM_DESIGN.md 3.5).

    python -m outreach.send            # dry-run: writes out/outbox/*.md, sends nothing
    python -m outreach.send --clear-pause

No AI agent can reach this file. The Gmail client is given to run() from outside; Phase 7 has
only a fake one (tests), real Gmail comes in Phase 9. A test reads every other module and fails
if one of them can send or sets a mail to `sending` / `sent`.

Guards, cheapest first; any "no" ends the run, not just one mail:
  1 lock out/send.lock   2 MODE   3 PAUSE   4 Mon-Fri 9:30-11:30 IST   5 bounce rate over 5%,
  or 50 sent and no reply (both set the pause)   6 today's budget = min(DAILY_NEW_LIMIT,
  5 / 10 / 15 by week since the first send, 25) minus mails already sent today.
Before each mail: still approved, the approved hash still matches, no reply / no / bounce from
the company, the contact not mailed before, not in do_not_contact or contacted.csv.
The mail is marked `sending` BEFORE Gmail is called. If the program dies in between it is
`stuck` at the next run and is never sent again by itself (a lost mail costs one company,
a double mail costs trust).
"""

import os
import random
import sqlite3
import time as _time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, time
from pathlib import Path

from outreach import approve, db
from outreach.find import norm_name, site_key
from outreach.log import IST, log

MAX_PER_DAY = 25
RAMP = (5, 10, 15)                  # new mails a day in week 1, 2, 3 and later
WINDOW = (time(9, 30), time(11, 30))
BOUNCE_LIMIT = 0.05
NO_REPLY_AFTER = 50
GAP = (300, 600)                    # seconds between two mails
LOCK_STALE = 3 * 3600               # ponytail: a lock is old after 3 h; no pid check (os.kill on
                                    # Windows would kill the process). Delete out/send.lock by hand.
SENT_LIKE = ("sent", "sending", "stuck")    # these count against today's limit


class GmailError(Exception):
    """What the Gmail client raises. status is the HTTP status (429 = quota)."""

    def __init__(self, status: int, message: str = ""):
        super().__init__(f"Gmail error {status}: {message}")
        self.status = status


@dataclass
class Report:
    mode: str
    sent: list[int] = field(default_factory=list)
    skipped: dict[int, str] = field(default_factory=dict)
    outbox: list[Path] = field(default_factory=list)
    would_stop: list[tuple[str, str]] = field(default_factory=list)   # dry-run: real-use guards
    stopped: str | None = None
    stuck: list[int] = field(default_factory=list)


# ---------------------------------------------------------------- numbers (status.py reads these)

def ist(now: datetime) -> datetime:
    return now.astimezone(IST)


def sent_today(conn: sqlite3.Connection, now: datetime) -> int:
    return conn.execute(
        f"SELECT COUNT(*) FROM mails WHERE status IN ({','.join('?' * len(SENT_LIKE))}) "
        "AND substr(sent_at, 1, 10) = ?", (*SENT_LIKE, ist(now).date().isoformat())).fetchone()[0]


def daily_limit(conn: sqlite3.Connection, settings, now: datetime) -> int:
    first = conn.execute(
        f"SELECT MIN(substr(sent_at, 1, 10)) FROM mails WHERE status IN "
        f"({','.join('?' * len(SENT_LIKE))})", SENT_LIKE).fetchone()[0]
    week = 0 if first is None else (ist(now).date() - date.fromisoformat(first)).days // 7
    return min(settings.daily_new_limit, RAMP[min(max(week, 0), len(RAMP) - 1)], MAX_PER_DAY)


def budget(conn: sqlite3.Connection, settings, now: datetime) -> int:
    return max(0, daily_limit(conn, settings, now) - sent_today(conn, now))


def rates(conn: sqlite3.Connection) -> dict:
    sent = conn.execute("SELECT COUNT(*) FROM mails WHERE status IN ('sent','stuck')").fetchone()[0]

    def n(*types):
        return conn.execute(f"SELECT COUNT(DISTINCT COALESCE(company_id, -id)) FROM events "
                            f"WHERE type IN ({','.join('?' * len(types))})", types).fetchone()[0]
    bounces, replies = n("bounce"), n("reply", "no")
    return {"sent": sent, "bounces": bounces, "replies": replies,
            "bounce_rate": bounces / sent if sent else 0.0,
            "reply_rate": replies / sent if sent else 0.0}


def pause_reason(conn: sqlite3.Connection, settings) -> str | None:
    if settings.pause:
        return "PAUSE=true in .env"
    r = conn.execute("SELECT why FROM flags WHERE name = 'pause'").fetchone()
    return None if r is None else (r["why"] or "pause flag set")


def set_pause(conn: sqlite3.Connection, why: str) -> None:
    with conn:
        conn.execute("INSERT OR REPLACE INTO flags (name, value, why) VALUES ('pause', '1', ?)",
                     (why,))


def clear_pause(conn: sqlite3.Connection) -> None:
    with conn:
        conn.execute("DELETE FROM flags WHERE name = 'pause'")


def window_problem(now: datetime) -> str | None:
    t = ist(now)
    if t.weekday() >= 5:
        return f"{t:%A} is not Monday to Friday"
    if not WINDOW[0] <= t.time() < WINDOW[1]:
        return f"{t:%H:%M} IST is outside 9:30-11:30"
    return None


def guard_failures(conn: sqlite3.Connection, settings, now: datetime) -> list[tuple[str, str]]:
    """Guards 3 to 6, in order, with the ones that fail. A real run stops at the first;
    a dry-run lists them all as "would have stopped"."""
    out = []
    if why := pause_reason(conn, settings):
        out.append(("pause", why))
    if why := window_problem(now):
        out.append(("time", why))
    r = rates(conn)
    if r["bounce_rate"] > BOUNCE_LIMIT:
        out.append(("bounce", f"bounce rate {r['bounce_rate']:.0%} is over {BOUNCE_LIMIT:.0%}"))
    if r["sent"] >= NO_REPLY_AFTER and r["replies"] == 0:
        out.append(("no_replies", f"{r['sent']} mails sent and no reply: fix the mail or the list"))
    if budget(conn, settings, now) <= 0:
        out.append(("daily_limit", f"today's limit of {daily_limit(conn, settings, now)} "
                                   "mails is reached"))
    return out


# ---------------------------------------------------------------- lock

def acquire(path: Path, now: datetime) -> bool:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                age = now.timestamp() - float(path.read_text().strip())
            except (ValueError, OSError):
                return False
            if age < LOCK_STALE:
                return False
            path.unlink(missing_ok=True)   # old: the program that made it is gone
            continue
        with os.fdopen(fd, "w") as f:
            f.write(str(now.timestamp()))
        return True
    return False


def unlock(path: Path) -> None:
    Path(path).unlink(missing_ok=True)


# ---------------------------------------------------------------- one mail

def mail_problem(conn: sqlite3.Connection, m: dict, rules, version: str | None
                 ) -> tuple[str, bool] | None:
    """(why this mail must not be sent now, whether its approval must be taken back)."""
    if m["status"] != "approved":
        return f"mail is {m['status']}, not approved", False
    if m["approved_hash"] != db.text_hash(m["subject"], m["body"], m["email"]):
        return "the text changed after it was approved", True
    if m["not_ready"] or not approve.LINK_LINE.search(m["body"]):
        return "not ready to send: resume link missing", True
    if version is not None and m["profile_version"] != version:
        return "written with an older resume or strategy", True
    ev = conn.execute(
        "SELECT type FROM events WHERE type IN ('reply','no','bounce') AND "
        "(company_id = ? OR mail_id IN (SELECT m2.id FROM mails m2 JOIN contacts k ON "
        "k.id = m2.contact_id WHERE k.company_id = ?)) LIMIT 1",
        (m["company_id"], m["company_id"])).fetchone()
    if ev:
        return f"the company already wrote back ({ev['type']})", False
    if conn.execute(f"SELECT 1 FROM mails WHERE contact_id = ? AND id != ? AND kind = ? AND "
                    f"status IN ({','.join('?' * len(SENT_LIKE))})",
                    (m["contact_id"], m["id"], m["kind"], *SENT_LIKE)).fetchone():
        return "this contact was mailed before", False
    mail_domain = site_key(m["email"].split("@")[-1])
    if (norm_name(m["company"]) in rules.block_names | rules.contacted_names
            or {site_key(m["domain"]), mail_domain} & (rules.block_domains
                                                       | rules.contacted_domains)):
        return "do not contact (profile.yaml or contacted.csv)", False
    return None


def claim(conn: sqlite3.Connection, m: dict, now: datetime) -> bool:
    """approved -> sending, only if the mail is still approved with this exact text."""
    with conn:
        n = conn.execute(
            "UPDATE mails SET status = 'sending', sent_at = ? WHERE id = ? AND "
            "status = 'approved' AND approved_hash = ? AND subject = ? AND body = ?",
            (ist(now).isoformat(timespec="seconds"), m["id"], m["approved_hash"],
             m["subject"], m["body"])).rowcount
    return n == 1


def sweep_stuck(conn: sqlite3.Connection) -> list[int]:
    """A mail still `sending` means the program died after the mark and maybe after Gmail
    answered. It is never sent again by itself: check the Sent folder."""
    with conn:
        ids = [r["id"] for r in conn.execute("SELECT id FROM mails WHERE status = 'sending'")]
        conn.execute("UPDATE mails SET status = 'stuck' WHERE status = 'sending'")
    return ids


def approved_ids(conn: sqlite3.Connection) -> list[int]:
    return [r["id"] for r in conn.execute(
        "SELECT m.id FROM mails m JOIN contacts k ON k.id = m.contact_id "
        "JOIN companies c ON c.id = k.company_id WHERE m.status = 'approved' "
        "ORDER BY COALESCE(c.score, -1) DESC, m.id")]


def take_back_approval(conn: sqlite3.Connection, mail_id: int) -> None:
    with conn:
        conn.execute("UPDATE mails SET status = 'passed', approved_hash = NULL, approved_at = NULL "
                     "WHERE id = ? AND status = 'approved'", (mail_id,))


# ---------------------------------------------------------------- the run

def dry_run(conn: sqlite3.Connection, settings, now: datetime, rules, version: str | None,
            out_dir: Path) -> Report:
    """Writes every approved mail to out/outbox/ and says which guards would have stopped it
    in real use. Touches no mail, no flag and no Gmail."""
    rep = Report(mode="dry-run")
    rep.would_stop = guard_failures(conn, settings, now)
    left = budget(conn, settings, now)
    outbox = Path(out_dir) / "outbox"
    outbox.mkdir(parents=True, exist_ok=True)
    for i, mid in enumerate(approved_ids(conn)):
        m = approve.load(conn, mid)
        problem = mail_problem(conn, m, rules, version)
        notes = [f"{n}: {w}" for n, w in rep.would_stop]
        if problem:
            notes.append(f"this mail would be skipped: {problem[0]}")
            rep.skipped[mid] = problem[0]
        if i >= left:
            notes.append(f"over today's limit ({left} left): it would wait for another day")
        text = [f"# DRY RUN: this mail was NOT sent (mail {mid}, {m['company']}, "
                f"score {m['score']}/10)", "",
                f"To: {m['email']}", f"Subject: {m['subject']}",
                f"Approved at: {m['approved_at']}", "", m["body"], "", "---",
                "In real use this mail would be stopped by:" if notes else
                "In real use no guard would stop this mail now."]
        text += [f"- {n}" for n in notes]
        path = outbox / f"{mid}.md"
        path.write_text("\n".join(text) + "\n", encoding="utf-8")
        rep.outbox.append(path)
    return rep


def run(conn: sqlite3.Connection, get_settings: Callable, gmail=None, *, rules,
        clock: Callable[[], datetime], out_dir: Path, version: str | None = None,
        sleep: Callable[[float], None] = _time.sleep,
        rng: Callable[[float, float], float] = random.uniform) -> Report:
    """One send run. get_settings is called again before each mail, so a change of PAUSE in
    .env during the run counts. clock, sleep and rng are given so tests need no waiting."""
    settings = get_settings()
    rep = Report(mode=settings.mode)
    lock = Path(out_dir) / "send.lock"
    if not acquire(lock, clock()):
        rep.stopped = "another send is running (out/send.lock)"
        return rep
    try:
        if settings.mode == "dry-run":                                  # guard 2
            return dry_run(conn, settings, clock(), rules, version, out_dir)
        if gmail is None:
            rep.stopped = "no Gmail client: real sending is built in Phase 9"
            return rep
        rep.stuck = sweep_stuck(conn)
        sent_one = False
        for mid in approved_ids(conn):
            if sent_one:                                                # 5 to 10 minutes apart
                sleep(rng(*GAP))
            now, settings = clock(), get_settings()
            if fails := guard_failures(conn, settings, now):            # guards 3 to 6, and 7
                name, why = fails[0]
                if name in ("bounce", "no_replies"):
                    set_pause(conn, why)
                rep.stopped = f"{name}: {why}"
                break
            m = approve.load(conn, mid)
            problem = mail_problem(conn, m, rules, version)
            if problem:
                rep.skipped[mid] = problem[0]
                if problem[1]:
                    take_back_approval(conn, mid)
                elif problem[0].startswith("the company already wrote back"):
                    db.cancel_company(conn, m["company_id"])
                continue
            if not claim(conn, m, now):                                 # step 8: rowcount 1
                rep.skipped[mid] = "another sender took this mail"
                continue
            try:
                answer = gmail.send(to=m["email"], subject=m["subject"], body=m["body"],
                                    thread_id=m["thread_id"])
            except GmailError as e:
                if e.status == 429:    # Gmail refused: nothing was sent, try again another day
                    with conn:
                        conn.execute("UPDATE mails SET status = 'approved', sent_at = NULL "
                                     "WHERE id = ? AND status = 'sending'", (mid,))
                    rep.stopped = f"Gmail quota (429): stop for today"
                else:
                    rep.stopped = _gmail_failed(conn, mid, str(e))
                break
            except Exception as e:   # unknown: the mail may have gone, so it is never retried
                rep.stopped = _gmail_failed(conn, mid, f"{type(e).__name__}: {e}")
                break
            with conn:
                conn.execute("UPDATE mails SET status = 'sent', gmail_id = ?, thread_id = ?, "
                             "sent_at = ? WHERE id = ? AND status = 'sending'",
                             (answer.get("id"), answer.get("threadId"),
                              ist(clock()).isoformat(timespec="seconds"), mid))
            rep.sent.append(mid)
            sent_one = True
        else:
            if not rep.sent and not rep.skipped:
                fails = guard_failures(conn, settings, clock())
                if fails and fails[0][0] in ("bounce", "no_replies"):
                    set_pause(conn, fails[0][1])
                rep.stopped = f"{fails[0][0]}: {fails[0][1]}" if fails else None
        return rep
    finally:
        unlock(lock)


def _gmail_failed(conn: sqlite3.Connection, mail_id: int, why: str) -> str:
    with conn:
        conn.execute("UPDATE mails SET status = 'stuck' WHERE id = ? AND status = 'sending'",
                     (mail_id,))
    set_pause(conn, f"Gmail error on mail {mail_id}: {why}")
    return f"Gmail error: mail {mail_id} is stuck (check the Sent folder), paused"


def main(argv: list[str] | None = None) -> None:
    import argparse

    from outreach import clean
    from outreach.config import ROOT, load_profile, load_settings
    from outreach.strategy import StrategyError, load_strategy, profile_version

    p = argparse.ArgumentParser(prog="python -m outreach.send")
    p.add_argument("--clear-pause", action="store_true",
                   help="remove the pause flag written by code (not PAUSE=true in .env)")
    args = p.parse_args(argv)
    settings = load_settings()
    conn = db.connect(settings.db_path)
    db.init_db(conn)
    if args.clear_pause:
        clear_pause(conn)
        print("pause flag removed (PAUSE=true in .env is yours to change)")
        return
    try:
        profile = load_profile(ROOT / "private" / "profile.yaml")
        strategy = load_strategy(ROOT / "private" / "strategy.yaml", profile)
        rules = clean.load_rules(settings.region, ROOT / "private" / "profile.yaml",
                                 ROOT / "private" / "contacted.csv")
    except (StrategyError, FileNotFoundError) as e:
        print(f"stopped: {e}")
        return
    version = profile_version(profile, strategy)
    if settings.mode in ("semi", "auto"):
        done = approve.auto_approve(conn, settings.mode, version)
        print(f"{len(done)} mails approved by code ({settings.mode} mode; mails with a warning "
              "wait for you)")
    rep = run(conn, load_settings, None, rules=rules, out_dir=settings.db_path.parent,
              version=version, clock=lambda: datetime.now(IST))
    log("send", path=settings.log_path, mode=rep.mode, sent=len(rep.sent),
        skipped=len(rep.skipped), stopped=rep.stopped, stuck=rep.stuck)
    if rep.mode == "dry-run":
        print(f"dry-run: {len(rep.outbox)} approved mails written to "
              f"{settings.db_path.parent / 'outbox'}; nothing was sent")
        for name, why in rep.would_stop:
            print(f"  in real use this would stop now: {name}: {why}")
    for mid, why in rep.skipped.items():
        print(f"  mail {mid} skipped: {why}")
    if rep.stopped:
        print(f"stopped: {rep.stopped}")


if __name__ == "__main__":
    main()
