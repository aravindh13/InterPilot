"""tracker.db: tables from SYSTEM_DESIGN.md 3.1, stage moves from 3.2, step loop from 3.3."""

import sqlite3
from collections.abc import Callable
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
  updated_at  TEXT NOT NULL DEFAULT (datetime('now'))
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
  source_url  TEXT NOT NULL,
  rank        INTEGER NOT NULL CHECK (rank IN (1, 2)),
  UNIQUE (company_id, rank)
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

CREATE TABLE IF NOT EXISTS flags (
  name   TEXT PRIMARY KEY,
  value  TEXT NOT NULL,
  why    TEXT
);
"""

TABLES = ("companies", "pages", "sentences", "facts", "contacts",
          "mails", "events", "llm_calls", "flags")

# SYSTEM_DESIGN.md 3.2. done, dropped and held are final: no code moves them on.
_PIPELINE = ["new", "cleaned", "read", "scouted", "has_contact", "written", "done"]
MOVES: dict[str, set[str]] = {s: {nxt} for s, nxt in zip(_PIPELINE, _PIPELINE[1:])}
for _s in _PIPELINE[:5]:  # new .. has_contact
    MOVES[_s] |= {"dropped", "held"}

# Columns a step may set while moving a company. Names are checked, never pasted in raw.
_FIELDS = {"name", "website", "city", "remote", "category", "team_size", "hiring",
           "can_pay", "code_score", "scout_json", "score", "reason"}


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


def clean_domain(domain: str) -> str:
    d = domain.strip().lower()
    return d.removeprefix("www.")


def add_company(conn: sqlite3.Connection, name: str, domain: str, source: str, **fields) -> int:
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


def hold(conn: sqlite3.Connection, company_id: int, reason: str) -> None:
    move(conn, company_id, "held", reason=reason)


def drop(conn: sqlite3.Connection, company_id: int, reason: str) -> None:
    move(conn, company_id, "dropped", reason=reason)


def run_step(conn: sqlite3.Connection, stage: str, next_stage: str,
             work: Callable[[sqlite3.Row], dict | None]) -> None:
    """SYSTEM_DESIGN.md 3.3. work returns fields to save. An error holds that row only.
    Ctrl+C (KeyboardInterrupt) stops the run; finished rows have moved, so a rerun skips them."""
    for row in rows_at_stage(conn, stage):
        try:
            fields = work(row) or {}
        except Exception as e:
            hold(conn, row["id"], f"{stage} error: {e}")
            continue
        move(conn, row["id"], next_stage, **fields)


if __name__ == "__main__":
    from outreach.config import load_settings

    settings = load_settings()
    init_db(connect(settings.db_path))
    print(f"tables ready in {settings.db_path}")
