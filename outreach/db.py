"""tracker.db: tables from SYSTEM_DESIGN.md 3.1, stage moves from 3.2, step loop from 3.3."""

import functools
import hashlib
import json
import os
import sqlite3
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS companies (
  id          INTEGER PRIMARY KEY,
  name        TEXT NOT NULL,
  domain      TEXT UNIQUE,
  website     TEXT,
  city        TEXT,
  remote      INTEGER NOT NULL DEFAULT 0,
  category    TEXT,
  source      TEXT NOT NULL,
  team_size   INTEGER,
  hiring      INTEGER,
  can_pay     INTEGER,
  code_score  INTEGER,
  scout_json  TEXT,
  score       INTEGER,
  stage       TEXT NOT NULL DEFAULT 'new' CHECK (stage IN
                ('new','cleaned','read','scouted','has_contact','written','done','dropped','held')),
  reason      TEXT,
  updated_at  TEXT NOT NULL DEFAULT (datetime('now')),
  import_json TEXT,                     -- what the import file said; never emails or phones
  contact_json TEXT,                    -- what contact.py checked (pages, emails, MX); no phones
  can_pay_why TEXT,                     -- the company's own sentence that set can_pay = 1
  decided_by  TEXT,                     -- 'rule' (final) or 'score' (can be scored again)
  profile_version TEXT                  -- profile + strategy version Scout scored with
);

CREATE TABLE IF NOT EXISTS pages (
  id          INTEGER PRIMARY KEY,
  company_id  INTEGER NOT NULL REFERENCES companies(id),
  url         TEXT NOT NULL UNIQUE,
  text        TEXT,
  ok          INTEGER NOT NULL,
  read_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sentences (
  id          INTEGER PRIMARY KEY,
  company_id  INTEGER NOT NULL REFERENCES companies(id),
  url         TEXT NOT NULL,
  text        TEXT NOT NULL,
  score       REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS facts (
  id          INTEGER PRIMARY KEY,
  company_id  INTEGER NOT NULL REFERENCES companies(id),
  text        TEXT NOT NULL,
  quote       TEXT NOT NULL,
  url         TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS contacts (
  id          INTEGER PRIMARY KEY,
  company_id  INTEGER NOT NULL REFERENCES companies(id),
  name        TEXT,
  role        TEXT,
  email       TEXT NOT NULL UNIQUE,
  source_url  TEXT NOT NULL,            -- where we found it: proof
  found_by    TEXT CHECK (found_by IN ('site','skrapp','hand')),
  mx          TEXT,                     -- the MX host that showed the domain can receive mail
  rank        INTEGER NOT NULL CHECK (rank IN (1, 2)),
  UNIQUE (company_id, rank)
);

CREATE TABLE IF NOT EXISTS skrapp_lookups (   -- every paid lookup, so nothing is paid twice
  id          INTEGER PRIMARY KEY,
  company_id  INTEGER NOT NULL REFERENCES companies(id),
  full_name   TEXT NOT NULL,
  domain      TEXT NOT NULL,
  http_status INTEGER NOT NULL,
  email       TEXT,
  quality     TEXT,
  at          TEXT NOT NULL DEFAULT (datetime('now')),
  UNIQUE (full_name, domain)
);

CREATE TABLE IF NOT EXISTS mails (
  id            INTEGER PRIMARY KEY,
  contact_id    INTEGER NOT NULL REFERENCES contacts(id),
  kind          TEXT NOT NULL CHECK (kind IN ('first','followup')),
  subject       TEXT NOT NULL,
  body          TEXT NOT NULL,
  linkedin_note TEXT,
  cv_version    TEXT,
  claims_json   TEXT,
  check_json    TEXT,
  tries         INTEGER NOT NULL DEFAULT 0,
  fixed_by_hand INTEGER NOT NULL DEFAULT 0,
  status        TEXT NOT NULL CHECK (status IN ('drafted','passed','approved','sending',
                  'sent','held','rejected','cancelled','stuck')),
  thread_id     TEXT,
  gmail_id      TEXT,
  sent_at       TEXT,
  profile_version TEXT,                 -- profile + strategy version the mail was written with
  not_ready     TEXT,                   -- why it may not be sent yet (e.g. resume link missing)
  tokens_json   TEXT,                   -- Writer and Checker tokens for this mail
  warnings      TEXT,                   -- JSON list of style problems left after the fix; a mail
                                        -- with warnings always waits for the user (semi and auto)
  UNIQUE (contact_id, kind)
);

CREATE TABLE IF NOT EXISTS events (
  id       INTEGER PRIMARY KEY,
  mail_id  INTEGER REFERENCES mails(id),
  type     TEXT NOT NULL CHECK (type IN ('bounce','reply','no','gmail_warning')),
  at       TEXT NOT NULL DEFAULT (datetime('now')),
  note     TEXT
);

CREATE TABLE IF NOT EXISTS llm_calls (
  key           TEXT PRIMARY KEY,
  agent         TEXT NOT NULL,
  model         TEXT NOT NULL,
  input_tokens  INTEGER,
  output_tokens INTEGER,
  output_json   TEXT,
  at            TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS llm_usage (   -- one row per AI call: free-plan limits survive a restart
  id        INTEGER PRIMARY KEY,
  provider  TEXT NOT NULL,
  at        REAL NOT NULL,                -- unix time
  tokens    INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS flags (
  name   TEXT PRIMARY KEY,
  value  TEXT NOT NULL,
  why    TEXT
);
"""

TABLES = ("companies", "pages", "sentences", "facts", "contacts",
          "mails", "events", "llm_calls", "llm_usage", "skrapp_lookups", "flags")

# SYSTEM_DESIGN.md 3.2. done, dropped and held are final: no code moves them on.
_PIPELINE = ["new", "cleaned", "read", "scouted", "has_contact", "written", "done"]
MOVES: dict[str, set[str]] = {s: {nxt} for s, nxt in zip(_PIPELINE, _PIPELINE[1:])}
for _s in _PIPELINE[:5]:  # new .. has_contact
    MOVES[_s] |= {"dropped", "held"}

# Only a person's command may take a company out of held (release), and only to these.
RELEASE_TO = {"new", "cleaned", "read", "scouted"}

# Columns a step may set while moving a company. Names are checked, never pasted in raw.
_FIELDS = {"name", "domain", "website", "city", "remote", "category", "team_size", "hiring",
           "can_pay", "code_score", "scout_json", "score", "reason", "import_json",
           "can_pay_why", "decided_by", "profile_version", "contact_json"}

# Added after Phase 1: init_db adds them to an older tracker.db.
_LATER_COLUMNS = ("import_json", "can_pay_why", "decided_by", "profile_version",
                  "contact_json", "released_at")   # released_at: AI answers before it count no more
# mails columns added in Phase 6
# Phase 7: approved_hash = hash of the text the user approved; approved_at = when
_LATER_MAIL_COLUMNS = ("profile_version", "not_ready", "tokens_json", "warnings",
                       "approved_hash", "approved_at", "message_id")   # message_id: Phase 10A
# Phase 6: a mail marked not ready (e.g. resume link missing) can never be approved or sent,
# whatever code tries. Made after the columns, so an older database gets them too.
_TRIGGERS = """
CREATE TRIGGER IF NOT EXISTS mails_not_ready_insert BEFORE INSERT ON mails
WHEN NEW.status IN ('approved','sending','sent') AND NEW.not_ready IS NOT NULL
BEGIN SELECT RAISE(ABORT, 'mail is not ready to send'); END;
CREATE TRIGGER IF NOT EXISTS mails_not_ready_update BEFORE UPDATE ON mails
WHEN NEW.status IN ('approved','sending','sent') AND NEW.not_ready IS NOT NULL
BEGIN SELECT RAISE(ABORT, 'mail is not ready to send'); END;
-- Phase 7: no mail is approved (or sending) without the hash of the text that was approved.
CREATE TRIGGER IF NOT EXISTS mails_hash_insert BEFORE INSERT ON mails
WHEN NEW.status IN ('approved','sending') AND NEW.approved_hash IS NULL AND NEW.not_ready IS NULL
BEGIN SELECT RAISE(ABORT, 'an approved mail needs the hash of the approved text'); END;
CREATE TRIGGER IF NOT EXISTS mails_hash_update BEFORE UPDATE ON mails
WHEN NEW.status IN ('approved','sending') AND NEW.approved_hash IS NULL AND NEW.not_ready IS NULL
BEGIN SELECT RAISE(ABORT, 'an approved mail needs the hash of the approved text'); END;
"""
# Mail statuses that were never sent and that refresh may replace.
UNSENT = ("drafted", "passed", "held", "approved")
# contacts columns added in Phase 5 (a CHECK is allowed in ADD COLUMN; old rows are NULL)
_LATER_CONTACT_COLUMNS = {
    "found_by": "TEXT CHECK (found_by IN ('site','skrapp','hand'))",
    "mx": "TEXT",
}


def text_hash(subject: str, body: str, email: str) -> str:
    """What an approval covers: the subject, the body and the address. Any change = no approval."""
    blob = json.dumps([subject, body, (email or "").strip().lower()], ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def cancel_company(conn: sqlite3.Connection, company_id: int) -> int:
    """After a reply, a "no" or a bounce: every unsent mail of the company is cancelled (its
    approval goes too) and the company is closed. Returns how many mails were cancelled."""
    with conn:
        n = conn.execute(
            "UPDATE mails SET status = 'cancelled', approved_hash = NULL, approved_at = NULL "
            f"WHERE status IN ({','.join('?' * len(UNSENT))}) AND contact_id IN "
            "(SELECT id FROM contacts WHERE company_id = ?)", (*UNSENT, company_id)).rowcount
        conn.execute("UPDATE companies SET stage = 'done', updated_at = datetime('now') "
                     "WHERE id = ? AND stage = 'written'", (company_id,))
        conn.execute("UPDATE companies SET stage = 'held', decided_by = 'rule', "
                     "reason = 'replied, said no or bounced: do not write', "
                     "updated_at = datetime('now') WHERE id = ? AND stage IN "
                     "('new','cleaned','read','scouted','has_contact')", (company_id,))
    return n


class Drop(Exception):
    """Raise inside a run_step work function: drop this company, with a reason.
    kind "rule" is final; kind "score" may be scored again after the resume changes."""

    def __init__(self, reason: str, kind: str = "rule", **fields):
        super().__init__(reason)
        self.reason, self.kind, self.fields = reason, kind, fields


class Hold(Exception):
    """Raise inside a run_step work function: hold this company for a person to look at.
    kind as for Drop; fields are saved with the hold (e.g. a Scout score)."""

    def __init__(self, reason: str, kind: str = "rule", **fields):
        super().__init__(reason)
        self.reason, self.kind, self.fields = reason, kind, fields


class Stop(Exception):
    """Raise inside a run_step work function to end the whole run (e.g. internet down).
    The current row is left exactly as it was."""


def connect(path: Path | str) -> sqlite3.Connection:
    """Path is required on purpose: tests can never open the real tracker.db by accident."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    # Columns added after Phase 1: upgrade a database made before them.
    cols = {r[1] for r in conn.execute("PRAGMA table_info(companies)")}
    with conn:
        for col in _LATER_COLUMNS:
            if col not in cols:
                conn.execute(f"ALTER TABLE companies ADD COLUMN {col} TEXT")
        ccols = {r[1] for r in conn.execute("PRAGMA table_info(contacts)")}
        for col, decl in _LATER_CONTACT_COLUMNS.items():
            if col not in ccols:
                conn.execute(f"ALTER TABLE contacts ADD COLUMN {col} {decl}")
        mcols = {r[1] for r in conn.execute("PRAGMA table_info(mails)")}
        for col in _LATER_MAIL_COLUMNS:
            if col not in mcols:
                conn.execute(f"ALTER TABLE mails ADD COLUMN {col} TEXT")
        # Phase 7: a reply can come from a company that was never mailed
        if "company_id" not in {r[1] for r in conn.execute("PRAGMA table_info(events)")}:
            conn.execute("ALTER TABLE events ADD COLUMN company_id INTEGER "
                         "REFERENCES companies(id)")
    conn.executescript(_TRIGGERS)


def clean_domain(domain: str | None) -> str | None:
    if domain is None:
        return None
    d = domain.strip().lower()
    return d.removeprefix("www.") or None


def add_company(conn: sqlite3.Connection, name: str, domain: str | None, source: str,
                **fields) -> int:
    """Raises sqlite3.IntegrityError if the domain is already stored."""
    bad = set(fields) - _FIELDS
    if bad:
        raise ValueError(f"unknown company fields: {sorted(bad)}")
    cols = {"name": name, "domain": clean_domain(domain), "source": source, **fields}
    marks = ", ".join("?" * len(cols))
    with conn:
        cur = conn.execute(f"INSERT INTO companies ({', '.join(cols)}) VALUES ({marks})",
                           tuple(cols.values()))
    return cur.lastrowid


def rows_at_stage(conn: sqlite3.Connection, stage: str) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM companies WHERE stage = ? ORDER BY id", (stage,)).fetchall()


def move(conn: sqlite3.Connection, company_id: int, to: str, **fields) -> None:
    """Move one company to the next stage. Illegal moves raise ValueError. One commit."""
    bad = set(fields) - _FIELDS
    if bad:
        raise ValueError(f"unknown company fields: {sorted(bad)}")
    row = conn.execute("SELECT stage FROM companies WHERE id = ?", (company_id,)).fetchone()
    if row is None:
        raise ValueError(f"no company with id {company_id}")
    if to not in MOVES.get(row["stage"], set()):
        raise ValueError(f"illegal move for company {company_id}: {row['stage']} -> {to}")
    sets = "".join(f", {k} = ?" for k in fields)
    with conn:
        conn.execute(
            f"UPDATE companies SET stage = ?, updated_at = datetime('now'){sets} "
            "WHERE id = ? AND stage = ?",
            (to, *fields.values(), company_id, row["stage"]),
        )


def hold(conn: sqlite3.Connection, company_id: int, reason: str, kind: str = "rule",
         **fields) -> None:
    move(conn, company_id, "held", reason=reason, decided_by=kind, **fields)


def drop(conn: sqlite3.Connection, company_id: int, reason: str, kind: str = "rule",
         **fields) -> None:
    move(conn, company_id, "dropped", reason=reason, decided_by=kind, **fields)


def release(conn: sqlite3.Connection, company_id: int, to_stage: str, note: str) -> None:
    """Take a held company back into the pipeline. ONLY for a person's command
    (python -m outreach.db release ...), never for a pipeline step. Dropped stays final.
    Its `held` mails go away, so the Writer writes a new one; no other mail is touched. The saved
    AI answers of this company count no more, or the same held mail would come back."""
    if to_stage not in RELEASE_TO:
        raise ValueError(f"release can go only to {sorted(RELEASE_TO)}, not {to_stage!r}")
    if not note.strip():
        raise ValueError("release needs a note saying why")
    row = conn.execute("SELECT stage, reason FROM companies WHERE id = ?",
                       (company_id,)).fetchone()
    if row is None:
        raise ValueError(f"no company with id {company_id}")
    if row["stage"] != "held":
        raise ValueError(f"company {company_id} is {row['stage']}, only held can be released")
    with conn:
        conn.execute(
            "UPDATE companies SET stage = ?, reason = ?, updated_at = datetime('now'), "
            "released_at = datetime('now') WHERE id = ? AND stage = 'held'",
            (to_stage, f"released by hand: {note} (was: {row['reason']})", company_id),
        )
        conn.execute("DELETE FROM mails WHERE status = 'held' AND contact_id IN "
                     "(SELECT id FROM contacts WHERE company_id = ?)", (company_id,))


def reopen_for_rescore(conn: sqlite3.Connection, company_id: int, note: str) -> list[dict]:
    """Send a Scout decision back to 'read' to be scored again (refresh command only,
    after the user says yes). Only score decisions and 'scouted' rows, never rule ones.
    A written company, or one held by write.py, is reopened only if none of its mails was
    ever sent: those unsent mails are deleted in the same transaction (UNIQUE(contact_id,
    kind) would block a new first mail) and returned so the caller can log them.
    Contacts are always kept."""
    row = conn.execute("SELECT stage, decided_by FROM companies WHERE id = ?",
                       (company_id,)).fetchone()
    if row is None:
        raise ValueError(f"no company with id {company_id}")
    mails = [dict(m) for m in conn.execute(
        "SELECT m.* FROM mails m JOIN contacts c ON m.contact_id = c.id "
        "WHERE c.company_id = ?", (company_id,))]
    all_unsent = all(m["status"] in UNSENT for m in mails)
    ok = (row["stage"] == "scouted"
          or (row["stage"] == "has_contact" and not mails)   # contacts rows are kept
          or (row["stage"] in ("held", "dropped") and row["decided_by"] == "score")
          or ((row["stage"] == "written" or (row["stage"] == "held"
                                              and row["decided_by"] == "write"))
              and all_unsent))
    if not ok:
        raise ValueError(f"company {company_id} ({row['stage']}, {row['decided_by']}) "
                         "cannot be scored again")
    with conn:
        if mails:
            conn.executemany("DELETE FROM mails WHERE id = ? AND status IN "
                             f"({','.join('?' * len(UNSENT))})",
                             [(m["id"], *UNSENT) for m in mails])
        conn.execute(
            "UPDATE companies SET stage = 'read', reason = ?, decided_by = NULL, "
            "updated_at = datetime('now') WHERE id = ? AND stage = ?",
            (note, company_id, row["stage"]))
    return mails


def contact_by_hand(conn: sqlite3.Connection, company_id: int, contact: dict) -> int:
    """Add a contact and move the company to has_contact in one transaction. ONLY for
    `python -m outreach.contact add`, a person's command, never for a pipeline step.
    Works for a scouted company, or one held for a contact (decided_by 'contact')."""
    cols = {"company_id": company_id, **contact}
    bad = set(cols) - {"company_id", "name", "role", "email", "source_url", "found_by", "mx",
                       "rank"}
    if bad:
        raise ValueError(f"unknown contact fields: {sorted(bad)}")
    with conn:
        cur = conn.execute(
            f"INSERT INTO contacts ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
            tuple(cols.values()))
        moved = conn.execute(
            "UPDATE companies SET stage = 'has_contact', decided_by = NULL, reason = NULL, "
            "updated_at = datetime('now') WHERE id = ? AND (stage = 'scouted' OR "
            "(stage = 'held' AND decided_by = 'contact'))", (company_id,)).rowcount
        if moved != 1:
            raise ValueError(f"company {company_id} is not scouted or held for a contact")
    return cur.lastrowid


_local = threading.local()


def set_row_guard(guard: Callable[[], None] | None) -> None:
    """The dashboard's job thread sets a function that runs before each company (it raises Stop
    on PAUSE or a stop request). It belongs to the calling thread only; None removes it."""
    _local.guard = guard


def row_guard() -> None:
    """Runs this thread's guard now (it raises Stop on PAUSE or a stop request)."""
    if guard := getattr(_local, "guard", None):
        guard()


def step_one(conn: sqlite3.Connection, row: sqlite3.Row, stage: str, next_stage: str,
             work: Callable[[sqlite3.Row], dict | None], counts: dict[str, int]) -> None:
    """One row of a step: move it, drop it or hold it. Stop and Ctrl+C pass through."""
    row_guard()     # may raise Stop: the row stays exactly as it was
    try:
        fields = work(row) or {}
    except Stop:
        raise
    except Drop as d:
        drop(conn, row["id"], d.reason, d.kind, **d.fields)
        counts["dropped"] += 1
        return
    except Hold as h:
        hold(conn, row["id"], h.reason, h.kind, **h.fields)
        counts["held"] += 1
        return
    except Exception as e:
        hold(conn, row["id"], f"{stage} error: {e}")
        counts["held"] += 1
        return
    move(conn, row["id"], next_stage, **{"reason": None, **fields})   # an old reason is over
    counts["moved"] += 1


def run_step(conn: sqlite3.Connection, stage: str, next_stage: str,
             work: Callable[[sqlite3.Row], dict | None],
             limit: int | None = None, ids: set[int] | None = None) -> dict[str, int]:
    """SYSTEM_DESIGN.md 3.3. work returns fields to save, or raises Drop / Hold / Stop.
    Any other error holds that row only. Stop and Ctrl+C (KeyboardInterrupt) end the run
    without touching the current row; finished rows have moved, so a rerun skips them."""
    counts = {"moved": 0, "dropped": 0, "held": 0}
    rows = [r for r in rows_at_stage(conn, stage) if ids is None or r["id"] in ids]
    for row in rows if limit is None else rows[:limit]:
        step_one(conn, row, stage, next_stage, work, counts)
    return counts


def _main(argv: list[str] | None = None) -> None:
    import argparse

    from outreach.config import load_settings
    from outreach.log import log

    p = argparse.ArgumentParser(prog="python -m outreach.db")
    sub = p.add_subparsers(dest="cmd")
    r = sub.add_parser("release", help="take a held company back (a person's decision)")
    r.add_argument("company_id", type=int)
    r.add_argument("to_stage", choices=sorted(RELEASE_TO))
    r.add_argument("note")
    args = p.parse_args(argv)

    settings = load_settings()
    conn = connect(settings.db_path)
    init_db(conn)
    if args.cmd == "release":
        release(conn, args.company_id, args.to_stage, args.note)
        log("release", path=settings.log_path, company_id=args.company_id,
            to_stage=args.to_stage, note=args.note)
        print(f"company {args.company_id} released to {args.to_stage}")
    else:
        print(f"tables ready in {settings.db_path}")


# ---------------------------------------------------------------- pause flag
# Same lines as send.set_pause / clear_pause / pause_reason: the dashboard may not import send.py.

def set_pause(conn: sqlite3.Connection, why: str) -> None:
    with conn:
        conn.execute("INSERT OR REPLACE INTO flags (name, value, why) VALUES ('pause', '1', ?)",
                     (why,))


def clear_pause(conn: sqlite3.Connection) -> None:
    with conn:
        conn.execute("DELETE FROM flags WHERE name = 'pause'")


def pause_reason(conn: sqlite3.Connection, settings) -> str | None:
    """Same answer as send.pause_reason: PAUSE=true in .env, or the pause flag."""
    if settings.pause:
        return "PAUSE=true in .env"
    r = conn.execute("SELECT why FROM flags WHERE name = 'pause'").fetchone()
    return None if r is None else (r["why"] or "pause flag set")


# ---------------------------------------------------------------- lock

LOCK_STALE = 3 * 3600               # seconds without a touch: nobody works on it any more


def _alive(pid: int) -> bool:
    """Is this program running? Only looks: never os.kill on Windows, it would end the program.
    ponytail: Windows can give an old number to a new program; then LOCK_STALE frees the lock."""
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except OSError:
            pass
        return True
    import ctypes
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype = wintypes.HANDLE
    k.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    k.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    k.CloseHandle.argtypes = (wintypes.HANDLE,)
    h = k.OpenProcess(0x1000, False, pid)           # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ctypes.get_last_error() != 87        # 87: no such program; else it may not be opened
    try:
        code = wintypes.DWORD()
        return not k.GetExitCodeProcess(h, ctypes.byref(code)) or code.value == 259  # still active
    finally:
        k.CloseHandle(h)


def lock_held(path: Path, now: datetime | None = None) -> bool:
    """False: no lock file, or one left by a program that is gone (its number is in the file)."""
    path, now = Path(path), time.time() if now is None else now.timestamp()
    try:
        text = path.read_text()
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        return True                     # another program is writing it right now
    try:
        at, *pid = text.split()
        if now - float(at) >= LOCK_STALE:
            return False
        return not pid or _alive(int(pid[0]))       # no number: made by an older version
    except ValueError:                  # empty or damaged: the program died while it wrote it
        try:
            return time.time() - path.stat().st_mtime < 60
        except OSError:
            return False


def acquire_lock(path: Path, now: datetime) -> bool:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            if lock_held(path, now):
                return False
            path.unlink(missing_ok=True)   # old: the program that made it is gone
            continue
        with os.fdopen(fd, "w") as f:
            f.write(f"{now.timestamp()} {os.getpid()}")
        return True
    return False


def touch_lock(path: Path) -> None:
    """A long run keeps its own lock fresh (LOCK_STALE). Only for the holder of the lock."""
    if Path(path).exists():
        try:
            Path(path).write_text(f"{time.time()} {os.getpid()}")
        except OSError:
            pass                        # read by another program right now: the next call does it


def unlock(path: Path) -> None:
    for _ in range(40):
        try:
            return Path(path).unlink(missing_ok=True)
        except PermissionError:         # Windows: another program reads it right now
            time.sleep(0.05)
    Path(path).unlink(missing_ok=True)


def alone(main):
    """For a terminal command that changes companies or mails: it takes out/run.lock like the
    dashboard does, so two of them never work at the same time."""
    @functools.wraps(main)
    def command(argv: list[str] | None = None):
        from outreach.config import ConfigError, load_settings
        try:
            lock = Path(load_settings().db_path).parent / "run.lock"
        except ConfigError as e:
            print(f"stopped: {e}")
            return None
        if not acquire_lock(lock, datetime.now()):
            print(f"stopped: another run is going ({lock.name}), maybe in the dashboard. Try again "
                  "when it ends")
            return None
        try:
            return main() if argv is None else main(argv)
        finally:
            unlock(lock)
    return command


if __name__ == "__main__":
    _main()
