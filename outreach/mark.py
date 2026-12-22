"""Mark by hand what happened after a mail (PRD R10).

    python -m outreach.mark reply|no|bounce COMPANY_ID [note]

    python -m outreach.mark answered COMPANY_ID          (you answered a reply: stop showing it)

    python -m outreach.mark was-sent|not-sent MAIL_ID     (a `stuck` mail, after you looked
                                                          in the Gmail Sent folder)

After any mark nothing more goes to that company: its unsent mails are cancelled, a company
not yet written is held, and send.py checks the events again before every mail. A bounce
rate over 5% sets the pause. Nothing here sends.
"""

import sqlite3

from pathlib import Path

from outreach import db, send

KINDS = ("reply", "no", "bounce")


def mark(conn: sqlite3.Connection, kind: str, company_id: int, note: str = "",
         at: str | None = None) -> dict:
    """Saves the event, cancels the company's unsent mails, pauses if bounces are over 5%.
    Returns {"cancelled": n, "paused": reason or None}."""
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}")
    if conn.execute("SELECT 1 FROM companies WHERE id = ?", (company_id,)).fetchone() is None:
        raise ValueError(f"no company with id {company_id}")
    last = conn.execute(
        "SELECT m.id FROM mails m JOIN contacts k ON k.id = m.contact_id WHERE k.company_id = ? "
        f"AND m.status IN ({','.join('?' * len(send.SENT_LIKE))}) ORDER BY m.sent_at DESC, m.id "
        "DESC LIMIT 1", (company_id, *send.SENT_LIKE)).fetchone()
    with conn:
        conn.execute("INSERT INTO events (mail_id, company_id, type, note, at) VALUES "
                     "(?, ?, ?, ?, COALESCE(?, datetime('now')))",
                     (last["id"] if last else None, company_id, kind, note or None, at))
    cancelled = db.cancel_company(conn, company_id)
    paused = None
    if kind == "bounce":
        r = send.rates(conn)
        if r["bounce_rate"] > send.BOUNCE_LIMIT:
            paused = f"bounce rate {r['bounce_rate']:.0%} is over {send.BOUNCE_LIMIT:.0%}"
            send.set_pause(conn, paused)
    return {"cancelled": cancelled, "paused": paused}


def answered(conn: sqlite3.Connection, company_id: int) -> None:
    """You answered the company's reply: status stops showing "reply today" for it."""
    if conn.execute("SELECT 1 FROM events WHERE company_id = ? AND type = 'reply'",
                    (company_id,)).fetchone() is None:
        raise ValueError(f"company {company_id} has no reply")
    with conn:
        conn.execute("INSERT OR REPLACE INTO flags (name, value, why) VALUES (?, '1', 'answered')",
                     (f"answered:{company_id}",))


def resolve(conn: sqlite3.Connection, mail_id: int, sent: bool,
            log_path: Path = send.SENT_LOG) -> str:
    """A `stuck` mail after you looked in Gmail. was-sent: it counts as sent. not-sent: it goes
    back to `passed` with its approval taken away (it needs approval again)."""
    row = conn.execute("SELECT status FROM mails WHERE id = ?", (mail_id,)).fetchone()
    if row is None or row["status"] != "stuck":
        raise ValueError(f"mail {mail_id} is "
                         f"{'not found' if row is None else row['status'] + ', not stuck'}")
    result = "sent" if sent else "not-sent"
    send.set_result(log_path, mail_id, result)      # first: if the log fails, nothing changed
    with conn:
        if sent:
            conn.execute("UPDATE mails SET status = 'sent' WHERE id = ? AND status = 'stuck'",
                         (mail_id,))
        else:
            conn.execute("UPDATE mails SET status = 'passed', approved_hash = NULL, "
                         "approved_at = NULL, sent_at = NULL WHERE id = ? AND status = 'stuck'",
                         (mail_id,))
    return result


def main(argv: list[str] | None = None) -> None:
    import argparse

    from outreach.config import load_settings
    from outreach.log import log

    p = argparse.ArgumentParser(prog="python -m outreach.mark")
    p.add_argument("kind", choices=KINDS + ("was-sent", "not-sent", "answered"))
    p.add_argument("company_id", type=int, help="company id (mail id for was-sent / not-sent)")
    p.add_argument("note", nargs="*")
    args = p.parse_args(argv)
    settings = load_settings()
    conn = db.connect(settings.db_path)
    db.init_db(conn)
    note = " ".join(args.note)
    if args.kind in ("was-sent", "not-sent"):
        try:
            result = resolve(conn, args.company_id, args.kind == "was-sent")
        except (ValueError, OSError) as e:
            print(f"stopped: {e}")
            return
        log("mark", path=settings.log_path, kind=args.kind, mail_id=args.company_id)
        print(f"mail {args.company_id}: {result}"
              + ("" if result == "sent" else " (needs approval again)"))
        return
    if args.kind == "answered":
        try:
            answered(conn, args.company_id)
        except ValueError as e:
            print(f"stopped: {e}")
            return
        print(f"company {args.company_id}: reply marked as answered")
        return
    try:
        res = mark(conn, args.kind, args.company_id, note)
    except ValueError as e:
        print(f"stopped: {e}")
        return
    log("mark", path=settings.log_path, kind=args.kind, company_id=args.company_id,
        note=note, **res)
    print(f"company {args.company_id} marked {args.kind}: {res['cancelled']} unsent mails "
          "cancelled; nothing more will be sent to it")
    if res["paused"]:
        print(f"PAUSED: {res['paused']}")


if __name__ == "__main__":
    main()
