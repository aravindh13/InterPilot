"""Approve, reject or edit passed mails by hand (PRD R8), and keep resume links up to date.

    python -m outreach.approve

Shows passed mails one by one, best company score first: the whole mail, the contact and
where its address came from, the facts with quote and URL, and every warning. Keys:
y approve, n reject (with a reason), e edit in Notepad, s skip, q quit.

Nothing here sends and nothing here uses an AI. An approval saves a hash of the subject,
body and address; send.py checks it again before every mail, so a changed mail is not sent.
The main work is in functions (queue, approve, reject, apply_edit, relink, review) that the
dashboard calls too; only main() reads the profile and files.
"""

import json
import re
import sqlite3
import subprocess
import tempfile
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from outreach import check, db, write
from outreach.log import LOCAL

LINK_LINE = re.compile(r"^My resume: (https://\S+)[ \t]*$", re.M)
ANY_LINK_LINE = re.compile(r"^My resume: .*$", re.M)


class Refused(Exception):
    """A mail may not be approved (or edited). The text says why."""


# ---------------------------------------------------------------- reading

def load(conn: sqlite3.Connection, mail_id: int) -> dict | None:
    r = conn.execute(
        "SELECT m.*, k.email, k.name AS contact_name, k.role, k.source_url, k.found_by, "
        "c.id AS company_id, c.name AS company, c.score, c.domain "
        "FROM mails m JOIN contacts k ON k.id = m.contact_id "
        "JOIN companies c ON c.id = k.company_id WHERE m.id = ?", (mail_id,)).fetchone()
    if r is None:
        return None
    m = dict(r)
    m["warning_list"] = json.loads(m["warnings"]) if m["warnings"] else []
    m["seen"] = db.text_hash(m["subject"], m["body"], m["email"])    # give it back with the answer
    return m


def _same_text(m: dict, seen: str | None) -> None:
    """seen: the hash of the text the person looked at (load()["seen"]). None = just loaded."""
    if seen is not None and seen != m["seen"]:
        raise Refused("the mail changed after you opened it, so nothing was done: look again")


def queue(conn: sqlite3.Connection) -> list[dict]:
    """Passed mails, best company score first (then oldest first)."""
    ids = [r["id"] for r in conn.execute(
        "SELECT m.id FROM mails m JOIN contacts k ON k.id = m.contact_id "
        "JOIN companies c ON c.id = k.company_id WHERE m.status = 'passed' "
        "ORDER BY COALESCE(c.score, -1) DESC, m.id")]
    return [load(conn, i) for i in ids]


def facts_of(conn: sqlite3.Connection, m: dict) -> tuple[list, int | None]:
    """The facts the Writer saw (with quote and URL) and the index of the one the opener used."""
    facts = write.facts_for(conn, {"id": m["company_id"], "name": m["company"]})
    used = None
    for part in json.loads(m["claims_json"] or "[]"):
        if part.get("part") == "opener" and part.get("fact_used"):
            used = int(part["fact_used"].split("_")[1]) - 1
    return facts, used


def render(conn: sqlite3.Connection, m: dict, pos: int = 1, total: int = 1) -> str:
    facts, used = facts_of(conn, m)
    who = " ".join(x for x in (m["contact_name"], f"({m['role']})" if m["role"] else "") if x)
    lines = [f"=== [{pos}/{total}] {m['company']} (company {m['company_id']}, "
             f"score {m['score']}/10, mail {m['id']}) ===",
             f"To: {who + ' ' if who else ''}<{m['email']}>",
             f"Address found by {m['found_by'] or '?'}, source: {m['source_url']}"]
    if m["not_ready"]:
        lines.append(f"!! {m['not_ready']}")
    red = [w for w in m["warning_list"] if w.startswith("RED")]
    if m["warning_list"]:
        lines.append(f"!! WARNINGS ({len(red)} RED, {len(m['warning_list']) - len(red)} yellow):")
        lines += [f"   - {w}" for w in m["warning_list"]]
    lines += ["", f"Subject: {m['subject']}", "", m["body"], "",
              f"LinkedIn note: {m['linkedin_note']}", "", "Facts (quote and URL):"]
    for i, f in enumerate(facts):
        lines.append(f"  {'*' if i == used else '-'} \"{f.quote}\" ({f.url})"
                     + ("   <- the opener uses this one" if i == used else ""))
    if not facts:
        lines.append("  (none saved)")
    return "\n".join(lines)


# ---------------------------------------------------------------- approve / reject

def text_problem(conn: sqlite3.Connection, m: dict, never=()) -> str | None:
    """Checked again on every approval and just before sending, because the list or the text may
    have changed since the mail was written: a never-mention phrase, or a link that is not from
    code. In a follow-up only the quoted first mail may hold links."""
    if hit := check.never_hit(m["subject"] + "\n" + m["body"], never):
        return f'the mail has "{hit}", which is on your never-mention list: edit it or write it again'
    if m["kind"] == "first":
        return f"link rule: {why}" if (why := write.link_problem(m["body"])) else None
    first = conn.execute("SELECT body FROM mails WHERE contact_id = ? AND kind = 'first'",
                         (m["contact_id"],)).fetchone()
    quoted = {x.strip() for x in first["body"].splitlines()} if first else set()
    own = "\n".join(x for x in m["body"].splitlines() if x.lstrip("> ").strip() not in quoted)
    if hit := check._LINK.search(own.replace(m["company"], "")):
        return f"link rule: a link that code did not add ({hit.group(0)})"
    return None


def approve(conn: sqlite3.Connection, mail_id: int, version: str | None = None,
            red_ok: bool = False, now: datetime | None = None,
            links: set[str] | None = None, seen: str | None = None, never=()) -> None:
    """passed -> approved, with the hash of the text. Raises Refused. links: write.code_links().
    seen: only this text may be approved (see _same_text).
    A preview is not a row here, so it can never get this far."""
    m = load(conn, mail_id)
    if m is None:
        raise Refused(f"no mail {mail_id} in the database (a preview can never be approved)")
    if m["status"] != "passed":
        raise Refused(f"mail {mail_id} is {m['status']}: only a passed mail can be approved")
    _same_text(m, seen)
    if write.PREVIEW_MARK in m["body"] or "PREVIEW:" in m["body"]:
        raise Refused("this text is a preview, it can never be approved")
    if m["not_ready"]:
        raise Refused(m["not_ready"])
    if not m["subject"].strip() or not m["body"].strip():
        raise Refused("the subject or the body is empty")
    # a follow-up is fixed text and quotes a mail that was already sent: no own link line, and
    # nothing in it depends on today's profile
    if m["kind"] == "first" and not LINK_LINE.search(m["body"]):
        raise Refused("not ready to send: the resume link is missing "
                      "(python -m outreach.strategy --resume-link URL)")
    if m["kind"] == "first" and (why := write.link_problem(m["body"], links)):
        raise Refused(f"link rule: {why}")
    if why := text_problem(conn, m, never):
        raise Refused(why)
    if m["kind"] == "first" and version is not None and m["profile_version"] != version:
        raise Refused("written with an older resume or strategy: write it again first (the button "
                      "in Review mails, or python -m outreach.refresh for all)")
    if any(w.startswith("RED") for w in m["warning_list"]) and not red_ok:
        raise Refused("this mail has a RED warning: it needs your explicit yes (type true)")
    at = (now or datetime.now(LOCAL)).isoformat(timespec="seconds")
    with conn:
        n = conn.execute(
            "UPDATE mails SET status = 'approved', approved_hash = ?, approved_at = ? "
            "WHERE id = ? AND status = 'passed' AND subject = ? AND body = ?",
            (m["seen"], at, mail_id,
             m["subject"], m["body"])).rowcount
    if n != 1:
        raise Refused("the mail changed while you read it: look at it again")


GATE = {"semi": 20, "auto": 50}     # mails sent in review mode before the mode may be used
GATE_MAX_FIXED = 2                  # of the first 20 sent, at most this many fixed by hand


def mode_problem(conn: sqlite3.Connection, mode: str) -> str | None:
    """Why semi / auto may not be used yet (None = fine, also for review and dry-run).
    ponytail: the first 20 sent count as the review ones; there is no per-mail mode column."""
    need = GATE.get(mode)
    if need is None:
        return None
    sent = conn.execute("SELECT COUNT(*) FROM mails WHERE status = ? AND kind = 'first'",
                        ("sent",)).fetchone()[0]
    if sent < 20:
        return f"{sent} of 20 sent in review mode: send 20 mails with MODE=review first"
    fixed = conn.execute("SELECT COALESCE(SUM(fixed_by_hand), 0) FROM (SELECT fixed_by_hand "
                         "FROM mails WHERE status = ? AND kind = 'first' ORDER BY id LIMIT 20)",
                         ("sent",)).fetchone()[0]
    if fixed > GATE_MAX_FIXED:
        return (f"{fixed} of the first 20 sent mails were fixed by hand "
                f"(at most {GATE_MAX_FIXED}): improve the writer first")
    if sent < need:
        return f"{sent} of {need} sent: auto needs {need} sent mails"
    return None


def auto_approve(conn: sqlite3.Connection, mode: str, version: str | None = None,
                 links: set[str] | None = None, never=()) -> list[int]:
    """semi and auto mode only, and only once mode_problem says the mode is earned. A mail
    with any warning, or not ready, always waits for a person. review and dry-run mode
    approve nothing by themselves."""
    done = []
    if mode not in ("semi", "auto") or mode_problem(conn, mode):
        return done
    for m in queue(conn):
        if m["warning_list"] or m["not_ready"]:
            continue
        try:
            approve(conn, m["id"], version, links=links, seen=m["seen"], never=never)
            done.append(m["id"])
        except Refused:
            pass
    return done


TAKEN = "nothing was done: the mail is being sent or was changed just now, look again"


def reject(conn: sqlite3.Connection, mail_id: int, reason: str) -> None:
    if not reason.strip():
        raise Refused("a reason is needed to reject a mail")
    m = load(conn, mail_id)
    if m is None or m["status"] not in ("passed", "approved"):
        raise Refused(f"mail {mail_id} cannot be rejected now")
    info = json.loads(m["check_json"] or "{}")
    info["rejected"] = reason.strip()
    with conn:
        n = conn.execute("UPDATE mails SET status = 'rejected', check_json = ?, approved_hash = NULL, "
                         "approved_at = NULL WHERE id = ? AND status IN ('passed','approved')",
                         (json.dumps(info, ensure_ascii=False), mail_id)).rowcount
    if n != 1:
        raise Refused(TAKEN)


# ---------------------------------------------------------------- edit

def edit_text(m: dict) -> str:
    return f"Subject: {m['subject']}\n\n{m['body']}"


def parse_edit(text: str) -> tuple[str, str]:
    first, _, rest = text.replace("\r\n", "\n").partition("\n")
    if not first.lower().startswith("subject:"):
        raise Refused('the first line must start with "Subject:"')
    return first.split(":", 1)[1].strip(), rest.strip("\n")


def hand_problems(conn: sqlite3.Connection, m: dict, subject: str, body: str,
                  links: set[str] | None = None, never=()) -> list[str]:
    """Code checks on a mail the user changed (0 tokens, no AI). RED = a doubt about truth or
    safety, yellow = style. Returns warnings, RED first."""
    red, yellow = [], []
    whole = subject + "\n" + body
    if not subject.strip():
        red.append("RED: the subject is empty")
    if hit := check._PLACEHOLDER.search(whole):
        red.append(f"RED: placeholder left in the mail: {hit.group(0)}")
    if m.get("kind") == "followup":   # fixed text + a quote of our own first mail (it has the link)
        if hit := check._PAY.search(whole):
            red.append(f"RED: the mail mentions pay ({hit.group(0)})")
        if why := text_problem(conn, {**m, "subject": subject, "body": body}, never):
            red.append(f"RED: {why}")
        return red
    if not LINK_LINE.search(body):
        red.append("RED: the resume link line is missing")
    if why := write.link_problem(whole, links):
        red.append(f"RED: {why}")
    rest = ANY_LINK_LINE.sub("", write._CODE_LINK.sub("", whole))
    if hit := check._LINK.search(rest):
        red.append(f"RED: a link or address was written in the text ({hit.group(0)}): "
                   "only the links code adds are allowed")
    if hit := check._PAY.search(whole):
        red.append(f"RED: the mail mentions pay ({hit.group(0)})")
    if hit := check.never_hit(whole, never):
        red.append(f'RED: the mail has "{hit}", which is on your never-mention list')
    if write.OPT_OUT not in body:
        red.append("RED: the line \"If this isn't for you, reply no ...\" is missing")
    # ponytail: "known" numbers = the mail as it was before this edit + the facts; a number
    # added in a first edit counts as known in the second. Keep the original if that matters.
    known = check.numbers(m["body"] + " " + m["subject"])
    for r in conn.execute("SELECT text, quote FROM facts WHERE company_id = ?",
                          (m["company_id"],)):
        known |= check.numbers(r["text"] + " " + r["quote"])
    for num in sorted(check.numbers(whole) - known):
        red.append(f"RED: the number {num} is not in a fact and was not in the mail before")
    if len(subject) > check.MAX_SUBJECT:
        yellow.append(f"yellow: the subject has {len(subject)} characters "
                      f"(max {check.MAX_SUBJECT})")
    main = re.split(r"^My resume:|" + re.escape(write.OPT_OUT), body, maxsplit=1, flags=re.M)[0]
    n = len(main.split())
    if not check.MIN_WORDS <= n <= check.MAX_WORDS:
        yellow.append(f"yellow: the main text has {n} words ({check.MIN_WORDS} to "
                      f"{check.MAX_WORDS} wanted)")
    if c := check._CLICHE.search(whole):
        yellow.append(f"yellow: cliché or flattery: {c.group(0)}")
    return red + yellow


def apply_edit(conn: sqlite3.Connection, mail_id: int, subject: str, body: str,
               links: set[str] | None = None, never=(), seen: str | None = None) -> dict:
    """The user changed the text. No AI: code checks only, counted as fixed by hand. The mail
    is `passed` again, its approval is gone, and its old AI warnings are replaced by the code
    checks (a person has read it). Returns {"changed", "warnings"}."""
    m = load(conn, mail_id)
    if m is None or m["status"] not in ("passed", "approved"):
        raise Refused(f"mail {mail_id} cannot be edited now")
    _same_text(m, seen)
    subject = subject.strip()
    if (subject, body) == (m["subject"], m["body"]):
        return {"changed": False, "warnings": m["warning_list"]}
    warnings = hand_problems(conn, m, subject, body, links, never)
    not_ready = (None if LINK_LINE.search(body) or m["kind"] == "followup"
                 else write.NOT_READY_LINK)
    info = json.loads(m["check_json"] or "{}")
    info["edited_by_hand"] = True
    with conn:
        n = conn.execute(
            "UPDATE mails SET subject = ?, body = ?, status = 'passed', fixed_by_hand = 1, "
            "approved_hash = NULL, approved_at = NULL, not_ready = ?, warnings = ?, "
            "check_json = ? WHERE id = ? AND status IN ('passed','approved') AND subject = ? "
            "AND body = ?",
            (subject, body, not_ready,
             json.dumps(warnings, ensure_ascii=False) if warnings else None,
             json.dumps(info, ensure_ascii=False), mail_id, m["subject"], m["body"])).rowcount
    if n != 1:
        raise Refused(TAKEN)
    return {"changed": True, "warnings": warnings}


def open_editor(text: str, ask: Callable[[str], str] = input) -> str:
    """Notepad on a temporary file. Notepad on Windows 11 can return at once, so the person
    confirms with Enter when the file is saved and closed."""
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "mail.txt"
        path.write_text(text, encoding="utf-8")
        subprocess.run(["notepad.exe", str(path)], check=False)
        ask("Save the file, close Notepad, then press Enter > ")
        return path.read_text(encoding="utf-8-sig")


# ---------------------------------------------------------------- resume link

def with_link(body: str, link: str) -> str | None:
    """The body with `My resume: <link>`: replaced if the line exists, else put before the
    opt-out line. None if it cannot be placed."""
    line = f"My resume: {link}"
    if ANY_LINK_LINE.search(body):
        return ANY_LINK_LINE.sub(lambda _: line, body, count=1)
    if write.OPT_OUT in body:
        return body.replace(write.OPT_OUT, f"{line}\n\n{write.OPT_OUT}", 1)
    return None


def relink(conn: sqlite3.Connection, strategy, only: set[str] | None = None) -> dict:
    """The resume link of a field changed: every unsent mail of that field gets the new link
    by code. No AI call and no new score. A mail whose text changed loses its approval."""
    updated = removed = 0
    for f in strategy.fields:
        if (only is not None and f.id not in only) or write._todo(f.resume_link):
            continue
        for r in conn.execute(
                "SELECT id, body, status, not_ready, approved_hash, approved_at FROM mails "
                f"WHERE cv_version = ? AND kind = 'first' AND status IN ({','.join('?' * len(db.UNSENT))})",
                (f.id, *db.UNSENT)).fetchall():
            new = with_link(r["body"], f.resume_link)
            if new is None or (new == r["body"] and r["not_ready"] in (None, write.NOT_READY_NAME)):
                continue
            flag = write.NOT_READY_NAME if r["not_ready"] == write.NOT_READY_NAME else None
            lost = r["status"] == "approved" and new != r["body"]
            with conn:
                n = conn.execute(          # not if send.py took it, or an edit changed it
                    "UPDATE mails SET body = ?, not_ready = ?, status = ?, approved_hash = ?, "
                    "approved_at = ? WHERE id = ? AND status = ? AND body = ?",
                    (new, flag, "passed" if lost else r["status"],
                     None if lost else r["approved_hash"], None if lost else r["approved_at"],
                     r["id"], r["status"], r["body"])).rowcount
            updated += n
            removed += n and lost
    return {"updated": updated, "approval_removed": removed}


_SIGN_LINE = re.compile(r"\+?[\d\s().-]{8,}|(?:LinkedIn|GitHub|Portfolio): https://\S+")

# The first line is a sentence, not a name: many words, or an end mark ("Asha R." and "Ravi Jr."
# end with an initial or a title, "P. V. S. N. Raju Kumar" has 6 words).
_SENTENCE = re.compile(r"^(?:\S+\s+){8}|[!?]$|(?<!\b\w)(?<!\b[JS]r)\.$")


def resign(conn: sqlite3.Connection, profile: dict, settings=None) -> dict:
    """Every unsent first mail gets today's signature, by code (no AI call). Only the block after
    the opt-out line changes; a changed mail loses its approval. A block you changed by hand
    (anything but name, phone and code's links) is left alone and listed in `by_hand`."""
    sign = write.signature(profile, settings)
    out = {"updated": 0, "approval_removed": 0, "by_hand": []}
    if write._todo(str(profile.get("name") or "TODO")):
        return out                      # no name yet: nothing to sign with
    for r in conn.execute(
            "SELECT id, body, status, not_ready FROM mails WHERE kind = 'first' "
            f"AND status IN ({','.join('?' * len(db.UNSENT))})", db.UNSENT).fetchall():
        if not (r["body"] or "").strip():
            continue                    # held before anything was written
        head, mark, tail = r["body"].rpartition(write.OPT_OUT)
        lines = tail.strip().splitlines()
        if not mark or (lines and (lines[0] != sign.splitlines()[0] and _SENTENCE.search(lines[0])
                                   or not all(_SIGN_LINE.fullmatch(x.strip()) for x in lines[1:]))):
            out["by_hand"].append(r["id"])
            continue
        new = f"{head}{mark}\n\n{sign}"
        flag = r["not_ready"]
        if flag == write.NOT_READY_NAME:            # there is a name now; is there a resume link?
            flag = None if LINK_LINE.search(new) else write.NOT_READY_LINK
        if new == r["body"] and flag == r["not_ready"]:
            continue
        lost = r["status"] == "approved"
        with conn:
            n = conn.execute("UPDATE mails SET body = ?, not_ready = ?, status = ?, "
                             "approved_hash = NULL, approved_at = NULL "
                             "WHERE id = ? AND body = ? AND status = ?",
                             (new, flag, "passed" if lost else r["status"], r["id"], r["body"],
                              r["status"])).rowcount
        out["updated"] += n
        out["approval_removed"] += n and lost
    return out


# ---------------------------------------------------------------- the loop

def review(conn: sqlite3.Connection, version: str | None = None, links: set[str] | None = None,
           ask: Callable[[str], str] = input, say: Callable[[str], None] = print,
           edit: Callable[[str], str] | None = None, never=()) -> dict:
    """Show passed mails one by one until none are left or the person quits."""
    edit = edit or (lambda t: open_editor(t, ask))
    counts = {"approved": 0, "rejected": 0, "edited": 0, "skipped": 0}
    skipped: set[int] = set()
    while True:
        items = [m for m in queue(conn) if m["id"] not in skipped]
        if not items:
            break
        m = items[0]
        say(render(conn, m, len(skipped) + 1, len(items) + len(skipped)))
        key = ask("[y] approve  [n] reject  [e] edit  [s] skip  [q] quit > ").strip().lower()
        try:
            if key == "q":
                break
            elif key == "s":
                skipped.add(m["id"])
                counts["skipped"] += 1
            elif key == "y":
                red_ok = False
                if any(w.startswith("RED") for w in m["warning_list"]):
                    red_ok = ask("RED warning. Type true to approve anyway > ").strip().lower() \
                        == "true"
                    if not red_ok:
                        say("not approved")
                        continue
                approve(conn, m["id"], version, red_ok, links=links, seen=m["seen"], never=never)
                counts["approved"] += 1
                say("approved")
            elif key == "n":
                reject(conn, m["id"], ask("Why reject? > "))
                counts["rejected"] += 1
                say("rejected")
            elif key == "e":
                subject, body = parse_edit(edit(edit_text(m)))
                res = apply_edit(conn, m["id"], subject, body, links, never, m["seen"])
                counts["edited"] += res["changed"]
                say("changed: counted as fixed by hand, approval needed again" if res["changed"]
                    else "no change")
            else:
                say("press y, n, e, s or q")
        except Refused as e:
            say(f"not done: {e}")
            if key == "n":
                continue
            if key == "y":
                skipped.add(m["id"])   # do not show the same refused mail forever
    return counts


def main(argv: list[str] | None = None) -> None:
    import argparse
    from outreach.config import ROOT, load_profile, load_settings
    from outreach.log import log
    from outreach.strategy import StrategyError, load_strategy, profile_version

    p = argparse.ArgumentParser(prog="python -m outreach.approve")
    p.add_argument("--sign", action="store_true",
                   help="put today's signature under every unsent mail (they need approval again)")
    args = p.parse_args(argv)
    settings = load_settings()
    try:
        profile = load_profile(ROOT / "private" / "profile.yaml")
        strategy = load_strategy(ROOT / "private" / "strategy.yaml", profile)
    except (StrategyError, FileNotFoundError) as e:
        print(f"stopped: {e}")
        return
    conn = db.connect(settings.db_path)
    db.init_db(conn)
    if args.sign:
        res = resign(conn, profile, settings)
        print(f"{res['updated']} unsent mails signed again, {res['approval_removed']} lost their "
              f"approval; changed by hand and left alone: {res['by_hand'] or 'none'}")
        return
    counts = review(conn, profile_version(profile, strategy),
                    write.code_links(profile, strategy, settings),
                    never=check.never_list(profile))
    log("approve", path=settings.log_path, **counts)
    print(f"approved {counts['approved']}, rejected {counts['rejected']}, "
          f"edited {counts['edited']}, skipped {counts['skipped']}")


if __name__ == "__main__":
    main()
