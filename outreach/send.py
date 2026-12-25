"""send.py: the ONLY file that may send a mail (CLAUDE.md rule 1, SYSTEM_DESIGN.md 3.5).

    python -m outreach.send            # dry-run: writes out/outbox/*.md, sends nothing
    python -m outreach.send --clear-pause

    python -m outreach.send --test-to-self   # one mail to my own address; no database

No AI agent can reach this file. The Gmail client is given to run() from outside (the real one is
outreach/gmail.py, made in main(); tests use a fake). A test reads every other module and fails
if one of them can send, imports the Gmail client or sets a mail to `sending` / `sent`.

Guards, cheapest first; any "no" ends the run, not just one mail:
  1 lock out/send.lock   2 MODE   3 PAUSE   4 Mon-Fri 9:30-11:30 local   5 bounce rate over 5%,
  or 50 sent and no reply (both set the pause)   6 today's budget = min(DAILY_NEW_LIMIT,
  5 / 10 / 15 by week since the first send, 25) minus mails already sent today.
Before the first mail: this is the one real database (out/tracker.db), the sent log
private/sent_log.csv can be read, and the mode gate is passed (approve.mode_problem).
Before each mail: still approved, the approved hash still matches, no reply / no / bounce from
the company, the contact not mailed before, not in do_not_contact or contacted.csv, and its email and
company domain are not in the sent log (a new database cannot bypass that).
The mail is marked `sending` (database, then sent log) BEFORE Gmail is called. If the program dies in between it is
`stuck` at the next run and is never sent again by itself (a lost mail costs one company,
a double mail costs trust).
"""

import csv
import hashlib
import json
import os
import random
import sqlite3
import time as _time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from outreach import approve, db, write
from outreach.config import ROOT, SEND_LIMITS
from outreach.find import norm_name, site_key
from outreach.log import LOCAL, log

MAX_PER_DAY = 25
RAMP = (5, 10, 15)                  # new mails a day in week 1, 2, 3 and later
BOUNCE_LIMIT = 0.05
NO_REPLY_AFTER = 50
GAP = (300, 600)                    # seconds between two mails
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

def local_time(now: datetime) -> datetime:
    return now.astimezone(LOCAL)


def sent_today(conn: sqlite3.Connection, now: datetime) -> int:
    return conn.execute(
        f"SELECT COUNT(*) FROM mails WHERE status IN ({','.join('?' * len(SENT_LIKE))}) "
        "AND substr(sent_at, 1, 10) = ?", (*SENT_LIKE, local_time(now).date().isoformat())).fetchone()[0]


def daily_limit(conn: sqlite3.Connection, settings, now: datetime) -> int:
    first = conn.execute(
        f"SELECT MIN(substr(sent_at, 1, 10)) FROM mails WHERE status IN "
        f"({','.join('?' * len(SENT_LIKE))})", SENT_LIKE).fetchone()[0]
    week = 0 if first is None else (local_time(now).date() - date.fromisoformat(first)).days // 7
    return min(settings.daily_new_limit, RAMP[min(max(week, 0), len(RAMP) - 1)], MAX_PER_DAY)


def budget(conn: sqlite3.Connection, settings, now: datetime) -> int:
    return max(0, daily_limit(conn, settings, now) - sent_today(conn, now))


def rates(conn: sqlite3.Connection) -> dict:
    sent = conn.execute("SELECT COUNT(*) FROM mails WHERE status IN ('sent','stuck') "
                        "AND kind = 'first'").fetchone()[0]    # follow-ups are not new mails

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


def window_problem(settings, now: datetime) -> str | None:
    """Monday to Friday and SEND_LIMITS are fixed; .env can only choose hours inside them."""
    t = local_time(now)
    if t.weekday() >= 5:
        return f"{t:%A} is not Monday to Friday"
    lo, hi = max(settings.send_start, SEND_LIMITS[0]), min(settings.send_end, SEND_LIMITS[1])
    if not lo <= t.time() < hi:
        return f"{t:%H:%M} is outside {lo.hour}:{lo:%M}-{hi.hour}:{hi:%M}"
    return None


def guard_failures(conn: sqlite3.Connection, settings, now: datetime) -> list[tuple[str, str]]:
    """Guards 3 to 6, in order, with the ones that fail. A real run stops at the first;
    a dry-run lists them all as "would have stopped"."""
    out = []
    if why := pause_reason(conn, settings):
        out.append(("pause", why))
    if why := window_problem(settings, now):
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


# ---------------------------------------------------------------- one database, sent log

SENT_LOG = ROOT / "private" / "sent_log.csv"
REAL_DB = ROOT / "out" / "tracker.db"
LOG_COLS = ("time", "company", "domain", "email_hash", "mail_id", "result")
LOG_BLOCKS = ("sending", "sent", "stuck")     # not-sent does not block


def real_db_problem(conn: sqlite3.Connection, real_db: Path = REAL_DB) -> str | None:
    """Real sending only from the one real database: a copy or a fresh file would not know
    what was already sent."""
    file = conn.execute("PRAGMA database_list").fetchone()[2]
    if not file or Path(file).resolve() != Path(real_db).resolve():
        return f"not the real database ({Path(real_db).as_posix()}): {file or 'in memory'}"
    return None


def email_hash(email: str) -> str:
    return hashlib.sha256(email.strip().lower().encode()).hexdigest()


def read_log(path: Path) -> list[dict]:
    """No file = no mail sent yet. A file that cannot be read raises (OSError, ValueError)."""
    path = Path(path)
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as f:
        r = csv.DictReader(f)
        if tuple(r.fieldnames or ()) != LOG_COLS:
            raise ValueError(f"{path.name}: unexpected columns")
        return list(r)


def log_line(path: Path, row: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, LOG_COLS)
        if new:
            w.writeheader()
        w.writerow(row)
        f.flush()
        os.fsync(f.fileno())


def set_result(path: Path, mail_id: int, result: str) -> None:
    """Changes the result of the newest line of this mail (tmp file + replace)."""
    rows = read_log(path)
    for r in reversed(rows):
        if r["mail_id"] == str(mail_id):
            r["result"] = result
            break
    else:
        raise ValueError(f"mail {mail_id} is not in the sent log")
    tmp = Path(path).with_suffix(".tmp")
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, LOG_COLS)
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, path)


def log_row(m: dict, result: str, now: datetime) -> dict:
    return {"time": local_time(now).isoformat(timespec="seconds"), "company": m["company"],
            "domain": site_key(m["domain"]) or "", "email_hash": email_hash(m["email"]),
            "mail_id": m["id"], "result": result}


def log_problem(rows: list[dict], m: dict) -> str | None:
    if m["kind"] == "followup":    # its address is in the log from the first mail: only itself blocks
        return next((f"already in the sent log (mail {r['mail_id']}, {r['result']})" for r in rows
                     if r["mail_id"] == str(m["id"]) and r["result"] in LOG_BLOCKS), None)
    h, d = email_hash(m["email"]), site_key(m["domain"])
    for r in rows:
        if r["result"] in LOG_BLOCKS and (r["email_hash"] == h or (d and r["domain"] == d)):
            return f"already in the sent log (mail {r['mail_id']}, {r['result']})"
    return None


# ---------------------------------------------------------------- one mail

def mail_problem(conn: sqlite3.Connection, m: dict, rules, version: str | None
                 ) -> tuple[str, bool] | None:
    """(why this mail must not be sent now, whether its approval must be taken back)."""
    if m["status"] != "approved":
        return f"mail is {m['status']}, not approved", False
    if m["approved_hash"] != db.text_hash(m["subject"], m["body"], m["email"]):
        return "the text changed after it was approved", True
    if m["not_ready"] or (m["kind"] == "first" and not approve.LINK_LINE.search(m["body"])):
        return "not ready to send: resume link missing", True
    if m["kind"] == "first" and version is not None and m["profile_version"] != version:
        return "written with an older resume or strategy", True
    if why := approve.text_problem(conn, m, rules.never):
        return why, True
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
            (local_time(now).isoformat(timespec="seconds"), m["id"], m["approved_hash"],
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
        "ORDER BY (m.kind = 'followup'), COALESCE(c.score, -1) DESC, m.id")]


def take_back_approval(conn: sqlite3.Connection, mail_id: int) -> None:
    with conn:
        conn.execute("UPDATE mails SET status = 'passed', approved_hash = NULL, approved_at = NULL "
                     "WHERE id = ? AND status = 'approved'", (mail_id,))


# ---------------------------------------------------------------- the run

def followup_problem(settings, reply_to: str | None, blocked: str | None = None) -> str | None:
    """What stops a follow-up only: the same words in a real run and in a dry-run."""
    if not settings.follow_ups:
        return "follow-up not sent: follow-ups are switched off"
    if blocked:
        return f"follow-up not sent: {blocked}"
    if not reply_to:
        return ("follow-up not sent: the first mail's Message-ID is unknown "
                "(run python -m outreach.inbox)")
    return None


def first_message_id(conn: sqlite3.Connection, m: dict) -> str | None:
    return conn.execute("SELECT message_id FROM mails WHERE contact_id = ? AND kind = 'first'",
                        (m["contact_id"],)).fetchone()[0]


def dry_run(conn: sqlite3.Connection, settings, now: datetime, rules, version: str | None,
            out_dir: Path, sent_log: Path | None = None) -> Report:
    """Writes every approved mail to out/outbox/ and says which guards would have stopped it
    in real use. Touches no mail, no flag and no Gmail."""
    rep = Report(mode="dry-run")
    rep.would_stop = guard_failures(conn, settings, now)
    left, used = budget(conn, settings, now), 0
    try:
        logged = read_log(sent_log) if sent_log else []
    except (OSError, ValueError):
        logged = []
        rep.would_stop.append(("sent_log", "the sent log cannot be read"))
    outbox = Path(out_dir) / "outbox"
    outbox.mkdir(parents=True, exist_ok=True)
    for mid in approved_ids(conn):
        m = approve.load(conn, mid)
        problem = mail_problem(conn, m, rules, version)
        if problem is None and m["kind"] == "followup" and (
                why := followup_problem(settings, first_message_id(conn, m))):
            problem = (why, False)
        if problem is None and (why := log_problem(logged, m)):
            problem = (why, False)
        notes = [f"{n}: {w}" for n, w in rep.would_stop]
        if problem:
            notes.append(f"this mail would be skipped: {problem[0]}")
            rep.skipped[mid] = problem[0]
        elif used >= left:
            notes.append(f"over today's limit ({left} left): it would wait for another day")
        else:
            used += 1                   # like a real run: a skipped mail uses nothing
        text = [f"# DRY RUN: this {'follow-up' if m['kind'] == 'followup' else 'mail'} was NOT sent "
                f"(mail {mid}, {m['company']}, "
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
        rng: Callable[[float, float], float] = random.uniform,
        sent_log: Path = SENT_LOG, real_db: Path = REAL_DB,
        inbox_check: Callable[[sqlite3.Connection], None] | None = None,
        scheduled: bool = False,
        setup: Callable[[], dict[str, str]] | None = None) -> Report:
    """One send run. get_settings is called again before each mail, so a change of PAUSE in
    .env during the run counts. clock, sleep and rng are given so tests need no waiting.
    inbox_check reads the inbox (inbox.run) and raises if it cannot: it runs before the first
    follow-up, and with no inbox_check, or if it fails, no follow-up is sent (new mails still go).
    scheduled: started by the Auto-send task; switching Auto-send off stops it before the next
    mail, never in the middle of one. setup is setup_check.missing: real sending needs it, and
    needs it to be empty (no check given = refused)."""
    settings = get_settings()
    rep = Report(mode=settings.mode)
    lock = Path(out_dir) / "send.lock"
    if not db.acquire_lock(lock, clock()):
        rep.stopped = "another send is running (out/send.lock)"
        return rep
    try:
        if settings.mode == "dry-run":                                  # guard 2
            return dry_run(conn, settings, clock(), rules, version, out_dir, sent_log)
        if why := real_db_problem(conn, real_db):
            rep.stopped = why
            return rep
        if why := approve.mode_problem(conn, settings.mode):
            rep.stopped = f"mode {settings.mode}: {why}"
            return rep
        if gone := {"setup": "it was not checked"} if setup is None else setup():
            rep.stopped = "the setup is not complete: " + "; ".join(gone.values())
            return rep
        try:
            logged = read_log(sent_log)
        except (OSError, ValueError) as e:
            rep.stopped = f"the sent log cannot be read ({e}): nothing sent"
            return rep
        if gmail is None:
            rep.stopped = "no Gmail client: real sending is built in Phase 9"
            return rep
        rep.stuck = sweep_stuck(conn)
        blocked = None          # why follow-ups cannot go (a reply must be seen before one is sent)
        if conn.execute("SELECT 1 FROM mails WHERE status = 'approved' AND kind = 'followup'"
                        ).fetchone():
            try:
                if inbox_check is None:
                    raise RuntimeError("the inbox was not read")
                inbox_check(conn)
            except Exception as e:      # any failure: no follow-up (the text of e has no token)
                blocked = f"the inbox could not be read ({type(e).__name__}: {e})"
        sent_one = False
        for mid in approved_ids(conn):
            if sent_one:                                                # 5 to 10 minutes apart
                sleep(rng(*GAP))
                sent_one = False        # one wait per sent mail, not one more for each skipped mail
            db.touch_lock(lock)         # a long run must not look like a dead one (LOCK_STALE)
            now, settings = clock(), get_settings()
            if scheduled and not settings.auto_send:
                rep.stopped = "Auto-send was switched off"
                break
            if fails := guard_failures(conn, settings, now):            # guards 3 to 6, and 7
                name, why = fails[0]
                if name in ("bounce", "no_replies"):
                    set_pause(conn, why)
                rep.stopped = f"{name}: {why}"
                break
            m = approve.load(conn, mid)
            problem = mail_problem(conn, m, rules, version)
            reply_to = None
            if problem is None and m["kind"] == "followup":
                reply_to = first_message_id(conn, m)
                if why := followup_problem(settings, reply_to, blocked):
                    problem = (why, False)
            if problem is None and (why := log_problem(logged, m)):
                problem = (why, False)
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
            row = log_row(m, "sending", now)
            try:
                log_line(sent_log, row)
            except OSError as e:     # no record, no mail: back to approved
                with conn:
                    conn.execute("UPDATE mails SET status = 'approved', sent_at = NULL "
                                 "WHERE id = ? AND status = 'sending'", (mid,))
                rep.stopped = f"the sent log cannot be written ({e}): nothing sent"
                break
            logged.append(row)
            try:
                answer = gmail.send(to=m["email"], subject=m["subject"], body=m["body"],
                                    thread_id=m["thread_id"], in_reply_to=reply_to)
            except GmailError as e:
                if e.status == 429:    # Gmail refused: nothing was sent, try again another day
                    with conn:
                        conn.execute("UPDATE mails SET status = 'approved', sent_at = NULL "
                                     "WHERE id = ? AND status = 'sending'", (mid,))
                    _log_result(sent_log, row, "not-sent")
                    rep.stopped = "Gmail quota (429): stop for today"
                else:
                    _log_result(sent_log, row, "stuck")
                    rep.stopped = _gmail_failed(conn, mid, str(e))
                break
            except Exception as e:   # unknown: the mail may have gone, so it is never retried
                _log_result(sent_log, row, "stuck")
                rep.stopped = _gmail_failed(conn, mid, f"{type(e).__name__}: {e}")
                break
            with conn:
                conn.execute("UPDATE mails SET status = 'sent', gmail_id = ?, thread_id = ?, "
                             "sent_at = ? WHERE id = ? AND status = 'sending'",
                             (answer.get("id"), answer.get("threadId"),
                              local_time(clock()).isoformat(timespec="seconds"), mid))
            rep.sent.append(mid)
            sent_one = True
            try:
                set_result(sent_log, mid, "sent")
                row["result"] = "sent"
            except (OSError, ValueError) as e:   # mail is sent: the database says so; stop
                why = f"mail {mid} is sent but the sent log was not updated ({e})"
                set_pause(conn, why)
                rep.stopped = why
                break
        else:
            if not rep.sent and not rep.skipped:
                fails = guard_failures(conn, settings, clock())
                if fails and fails[0][0] in ("bounce", "no_replies"):
                    set_pause(conn, fails[0][1])
                rep.stopped = f"{fails[0][0]}: {fails[0][1]}" if fails else None
        return rep
    finally:
        db.unlock(lock)


def _log_result(path: Path, row: dict, result: str) -> None:
    """Best effort: a line left at `sending` blocks that email and domain just the same."""
    try:
        set_result(path, row["mail_id"], result)
        row["result"] = result
    except (OSError, ValueError):
        pass


def _gmail_failed(conn: sqlite3.Connection, mail_id: int, why: str) -> str:
    with conn:
        conn.execute("UPDATE mails SET status = 'stuck' WHERE id = ? AND status = 'sending'",
                     (mail_id,))
    set_pause(conn, f"Gmail error on mail {mail_id}: {why}")
    return f"Gmail error: mail {mail_id} is stuck (check the Sent folder), paused"


def save_last(out_dir: Path, rep: Report, scheduled: bool) -> None:
    """out/last_send.json: what the last send run did, for the dashboard. No address, no text."""
    try:
        (Path(out_dir) / "last_send.json").write_text(json.dumps({
            "time": datetime.now(LOCAL).isoformat(timespec="seconds"), "mode": rep.mode,
            "sent": len(rep.sent), "skipped": len(rep.skipped), "stuck": len(rep.stuck),
            "stopped": rep.stopped, "scheduled": scheduled}), encoding="utf-8")
    except OSError:
        pass                    # only information; the run itself stands


TEST_SUBJECT = "InternPilot test"
TEST_TEXT = ("Hi,\n\nThis is a test of the InternPilot sender, sent only to my own address. "
             "Check the line breaks, the resume link and the signature below. "
             "No company was mailed.")


def send_test_mail(settings, profile: dict, strategy, gmail) -> str:
    """One mail to my own address (profile.yaml code_only.email, no other). Ignores MODE, the
    company list, the daily limit and the time window; touches no database. Built like a real
    mail (write.assemble), so line breaks, resume link, opt-out line and signature are real."""
    if settings.pause:
        return "stopped: PAUSE=true in .env"
    to = (profile.get("code_only") or {}).get("email")
    if not to:
        return "stopped: no email in profile.yaml (code_only: email)"
    body, not_ready = write.assemble(TEST_TEXT, strategy.fields[0], profile, settings)
    gmail.send(to=to, subject=TEST_SUBJECT, body=body)
    return f"test mail sent to {to}" + (f" (note: {not_ready})" if not_ready else "")


def main(argv: list[str] | None = None) -> None:
    import argparse

    from outreach import check, clean, gmail, gmail_read, inbox, setup_check
    from outreach.config import ROOT, ConfigError, load_profile, load_settings
    from outreach.strategy import StrategyError, load_strategy, profile_version

    p = argparse.ArgumentParser(prog="python -m outreach.send")
    p.add_argument("--clear-pause", action="store_true",
                   help="remove the pause flag written by code (not PAUSE=true in .env)")
    p.add_argument("--test-to-self", action="store_true",
                   help="send one test mail to my own address (logs in the first time); "
                        "no database, any mode")
    p.add_argument("--login", action="store_true", help="only log in to Gmail; sends nothing")
    p.add_argument("--scheduled", action="store_true",
                   help="for the Auto-send task: same guards, and it stops when Auto-send is off")
    args = p.parse_args(argv)
    try:
        settings, bad = load_settings(), None
        out_dir = settings.db_path.parent
    except ConfigError as e:            # nobody sees a scheduled run: the dashboard must show it
        settings, bad, out_dir = None, str(e), ROOT / "out"
    if args.scheduled:
        # pythonw has no console: what this run says goes to a file
        import sys
        out_dir.mkdir(parents=True, exist_ok=True)
        sys.stdout = sys.stderr = open(out_dir / "send_task.log", "a", encoding="utf-8", buffering=1)
        print(f"--- {datetime.now(LOCAL):%Y-%m-%d %H:%M}")

    def stop(why: str) -> None:
        print(f"stopped: {why}")
        save_last(out_dir, Report(settings.mode if settings else "?", stopped=why), args.scheduled)

    if bad:
        stop(bad)
        return
    if args.scheduled and not settings.auto_send:
        stop("Auto-send is off")
        return
    if args.login:
        try:
            gmail.connect(settings, login="again")
            print("logged in (nothing was sent)")
        except gmail.NoLogin as e:
            print(f"stopped: {e}")
        return
    if args.test_to_self:
        try:
            profile = load_profile(ROOT / "private" / "profile.yaml")
            strategy = load_strategy(ROOT / "private" / "strategy.yaml", profile)
            print(send_test_mail(settings, profile, strategy,
                                 gmail.connect(settings, login=True)))
        except (StrategyError, FileNotFoundError, gmail.NoLogin, GmailError) as e:
            print(f"stopped: {e}")
        return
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
    except (StrategyError, FileNotFoundError, ConfigError) as e:
        stop(str(e))
        return
    version = profile_version(profile, strategy)
    try:
        client = None if settings.mode == "dry-run" else gmail.connect(settings)
    except gmail.NoLogin as e:
        stop(str(e))
        return
    if settings.mode in ("semi", "auto"):
        done = approve.auto_approve(conn, settings.mode, version,
                                    write.code_links(profile, strategy, settings),
                                    check.never_list(profile))
        print(f"{len(done)} mails approved by code ({settings.mode} mode; mails with a warning "
              "wait for you)")
    def inbox_check(c):      # read-only login (gmail_read_token.json); never opens a browser here
        reader = gmail_read.connect_read(settings)
        inbox.run(c, reader)

    rep = run(conn, load_settings, client, rules=rules, out_dir=settings.db_path.parent,
              version=version, clock=lambda: datetime.now(LOCAL),
              inbox_check=None if settings.mode == "dry-run" else inbox_check,
              scheduled=args.scheduled, setup=lambda: setup_check.missing(load_settings()))
    save_last(out_dir, rep, args.scheduled)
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
