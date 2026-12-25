"""Follow-ups (Phase 10A): one per contact, in the same thread, no AI, fixed text.

    created by `python -m outreach.inbox` (after it read the replies), as `passed` mails;
    you approve them like any mail and send.py sends them (new mails first, same daily limit).

Due = the first mail was sent 4 or more working days ago (Monday to Friday; holidays are not
counted) and the company has not replied, said no or bounced. A follow-up is never made twice for
a contact, even if it was rejected or cancelled (UNIQUE contact_id + kind).
"""

import sqlite3
from datetime import date, datetime, timedelta

from outreach.check import first_name

WORKING_DAYS = 4
TEXT = ("Just following up on my note below. I'd still love to hear if a paid internship could "
        "work. If not, no problem at all.")


def working_days(start: date, end: date) -> int:
    """Monday-Friday days after `start` up to and including `end`."""
    return sum((start + timedelta(days=i)).weekday() < 5 for i in range(1, (end - start).days + 1))


def due(conn: sqlite3.Connection, now: datetime, need_id: bool = True) -> list[dict]:
    """First mails that are ready for their follow-up. need_id: the first mail's Message-ID is
    known (inbox.py saves it); without it Gmail could not put the follow-up in the thread."""
    out = []
    for r in conn.execute(
            "SELECT m.id, m.contact_id, m.subject, m.body, m.sent_at, m.thread_id, m.message_id, "
            "m.cv_version, k.name AS contact_name, c.id AS company_id, c.name AS company "
            "FROM mails m JOIN contacts k ON k.id = m.contact_id "
            "JOIN companies c ON c.id = k.company_id "
            "WHERE m.kind = 'first' AND m.status = ? AND m.thread_id IS NOT NULL "
            "AND NOT EXISTS (SELECT 1 FROM mails f WHERE f.contact_id = m.contact_id "
            "AND f.kind = 'followup') "
            "AND NOT EXISTS (SELECT 1 FROM events e WHERE e.type IN ('reply','no','bounce') "
            "AND (e.company_id = c.id OR e.mail_id IN (SELECT m2.id FROM mails m2 JOIN contacts "
            "k2 ON k2.id = m2.contact_id WHERE k2.company_id = c.id))) ORDER BY m.id", ("sent",)):
        if need_id and not r["message_id"]:
            continue
        sent = date.fromisoformat((r["sent_at"] or "")[:10])
        if working_days(sent, now.date()) >= WORKING_DAYS:
            out.append(dict(r))
    return out


def text_for(first: dict, name: str) -> str:
    """Signed with the name only: the quoted first mail already has the links."""
    who = first_name(first["contact_name"])
    when = datetime.fromisoformat(first["sent_at"]).strftime("%d %b %Y")
    quoted = "\n".join(f"> {line}".rstrip() for line in first["body"].splitlines())
    return (f"Hi {who or first['company'] + ' team'},\n\n{TEXT}\n\n{name}\n\n"
            f"On {when} I wrote:\n{quoted}")


def create_due(conn: sqlite3.Connection, now: datetime, version: str | None,
               name: str) -> list[int]:
    """Makes a `passed` follow-up mail for every due first mail. Returns the new mail ids."""
    ids = []
    for first in due(conn, now):
        with conn:
            cur = conn.execute(
                "INSERT INTO mails (contact_id, kind, subject, body, cv_version, status, "
                "thread_id, profile_version) VALUES (?, 'followup', ?, ?, ?, 'passed', ?, ?)",
                (first["contact_id"], "Re: " + first["subject"], text_for(first, name),
                 first["cv_version"], first["thread_id"], version))
        ids.append(cur.lastrowid)
    return ids
