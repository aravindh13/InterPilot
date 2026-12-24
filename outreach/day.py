"""The "Start my day" button: replies, follow-ups, today's signature, saved search files, then the
full pipeline. Every step already exists; this file only puts them in order.

run.run_today runs it (steps=make(...)), so the backup, the lock, Stop, PAUSE and the progress are
the same as for a normal run. It never approves and never sends.
"""

import csv
import os
import sqlite3
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from outreach import approve, db, find, inbox, run

SEARCHES = "private/searches"       # put a search file here; it goes to done/ after the import


def source_of(path: Path) -> str | None:
    """Which kind of search file this is, from its ending and its first line."""
    kind = {".jsonl": "maps", ".json": "apify"}.get(path.suffix.lower())
    if kind or path.suffix.lower() != ".csv":
        return kind
    with open(path, newline="", encoding="utf-8-sig") as f:
        head = {h.strip().lower() for h in next(csv.reader(f), [])}
    return "outscraper" if head & {"site", "subtypes", "full_address"} else "manual"


def import_searches(conn: sqlite3.Connection, folder: Path, now: datetime) -> tuple[int, list[str]]:
    """(new companies, notes). A file that cannot be read stays where it is."""
    added, notes = 0, []
    for path in sorted(p for p in Path(folder).glob("*") if p.is_file()) if Path(folder).is_dir() else []:
        try:
            source = source_of(path)
            if source is None:
                notes.append(f"{path.name}: not a search file (.jsonl, .json or .csv)")
                continue
            c = find.import_file(conn, source, path)
        except (ValueError, OSError, csv.Error) as e:
            notes.append(f"{path.name} could not be read: {e}")
            continue
        added += c.added
        done = path.parent / "done"
        notes.append(f"{path.name}: {c.added} new companies, {c.duplicate} known"
                     + (f", {c.bad} lines could not be read" if c.bad else ""))
        try:
            done.mkdir(exist_ok=True)
            os.replace(path, done / f"{now:%Y%m%d-%H%M%S}-{path.name}")
        except OSError:                 # open in Excel: next time every line of it is known
            notes.append(f"{path.name} is open in another program (Excel?), so it stays in the "
                         "folder. Close it there")
    return added, notes


def make(settings, root: Path, notes: list[str], now: datetime, connect=None,
         pipeline: Callable = run.run_all) -> Callable:
    """The steps for run.run_today. notes is filled as it goes (the page shows it, also after
    Stop). connect(settings) gives the read-only Gmail reader (tests give a fake)."""
    def steps(conn: sqlite3.Connection, ctx, on_step=None) -> dict:
        note = on_step or (lambda name: None)
        note("inbox")
        db.row_guard()                              # Stop and PAUSE count before each step here
        notes.extend(inbox.morning(conn, settings, ctx.profile, ctx.strategy, now, connect))
        db.row_guard()
        r = approve.resign(conn, ctx.profile, settings)
        if r["updated"]:
            notes.append(f"{r['updated']} unsent mails got today's signature"
                         + (f"; {r['approval_removed']} need your approval again"
                            if r["approval_removed"] else ""))
        if r["by_hand"]:
            notes.append("signature changed by hand, left alone: mail "
                         + ", ".join(map(str, r["by_hand"])))
        note("find")
        db.row_guard()
        notes.extend(import_searches(conn, Path(root) / SEARCHES, now)[1])
        out = pipeline(conn, ctx, on_step=on_step)
        ready = conn.execute("SELECT COUNT(*) FROM mails WHERE status = 'passed'").fetchone()[0]
        out["message"] = f"{ready} mail{'' if ready == 1 else 's'} ready to review"
        return out
    return steps
