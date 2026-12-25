"""One screen: where everything stands and what to do next (PRD R11).

    python -m outreach.status

report() returns a dict and render() makes the text; the dashboard uses the same functions.
Reads only: it changes nothing.
"""

import json
import sqlite3
from datetime import datetime

from outreach import approve, db, followup, send
from outreach.log import local_text

FIRST_N = 20     # "move on only if 2 or fewer of the first 20 mails needed fixing"


def _count(conn, sql, *args) -> dict:
    return {r[0]: r[1] for r in conn.execute(sql, args)}


def report(conn: sqlite3.Connection, settings, now: datetime, version: str | None = None) -> dict:
    stages = _count(conn, "SELECT stage, COUNT(*) FROM companies GROUP BY stage")
    mails = _count(conn, "SELECT status, COUNT(*) FROM mails GROUP BY status")
    held = [dict(r) for r in conn.execute(
        "SELECT id, name, reason FROM companies WHERE stage = 'held' ORDER BY id")]
    held_mails = []
    for r in conn.execute("SELECT m.id, c.name, m.check_json FROM mails m JOIN contacts k ON "
                          "k.id = m.contact_id JOIN companies c ON c.id = k.company_id "
                          "WHERE m.status = 'held' ORDER BY m.id"):
        held_mails.append({"id": r["id"], "company": r["name"],
                           "reason": json.loads(r["check_json"] or "{}").get("reason")})
    red = yellow = 0
    for r in conn.execute("SELECT warnings FROM mails WHERE status IN ('passed','approved') "
                          "AND warnings IS NOT NULL"):
        for w in json.loads(r["warnings"]):
            red += w.startswith("RED")
            yellow += not w.startswith("RED")
    stuck = [dict(r) for r in conn.execute(
        "SELECT m.id, c.name AS company, k.email, m.sent_at FROM mails m JOIN contacts k ON "
        "k.id = m.contact_id JOIN companies c ON c.id = k.company_id "
        "WHERE m.status IN ('sending','stuck') ORDER BY m.id")]
    first = conn.execute(
        f"SELECT fixed_by_hand FROM (SELECT id, fixed_by_hand FROM mails WHERE status NOT IN "
        f"('drafted','held','cancelled') ORDER BY id LIMIT {FIRST_N})").fetchall()
    rt = send.rates(conn)
    pause = send.pause_reason(conn, settings)
    # replies nobody answered yet ("reply today"): `mark answered ID` takes one off the list
    reply_today = [dict(r) for r in conn.execute(
        "SELECT e.company_id, c.name AS company, MAX(e.at) AS at FROM events e JOIN companies c "
        "ON c.id = e.company_id WHERE e.type = 'reply' AND NOT EXISTS (SELECT 1 FROM flags f "
        "WHERE f.name = 'answered:' || e.company_id) GROUP BY e.company_id ORDER BY at")]
    for r in reply_today:
        r["at"] = local_text(r["at"])
    fu = _count(conn, "SELECT status, COUNT(*) FROM mails WHERE kind = 'followup' GROUP BY status")
    rep = {
        "reply_today": reply_today,
        "followups": {"due": len(followup.due(conn, now, need_id=False)) if settings.follow_ups else 0,
                      "waiting": fu.get("passed", 0) + fu.get("approved", 0),
                      "sent": fu.get("sent", 0)},
        "mode": settings.mode, "mode_problem": approve.mode_problem(conn, settings.mode),
        "stages": stages, "mails": mails, "held": held,
        "held_mails": held_mails, "warnings": {"red": red, "yellow": yellow},
        "sent_today": send.sent_today(conn, now), "limit": send.daily_limit(conn, settings, now),
        "rates": rt, "stuck": stuck, "pause": pause,
        "fixed_by_hand": {"fixed": sum(r[0] for r in first), "of": len(first)},
        "not_ready": conn.execute("SELECT COUNT(*) FROM mails WHERE not_ready IS NOT NULL AND "
                                  "status IN ('drafted','passed','held')").fetchone()[0],
        "stale": 0 if version is None else conn.execute(
            "SELECT COUNT(*) FROM mails WHERE status IN ('passed','approved') AND "
            "kind = 'first' AND profile_version != ?", (version,)).fetchone()[0],
        "time_problem": send.window_problem(settings, now),
    }
    rep["next"] = next_steps(rep)
    return rep


def next_steps(r: dict) -> list[str]:
    todo = []
    m = r["mails"]
    for x in r["reply_today"]:
        todo.append(f"REPLY TODAY: {x['company']} wrote back on {x['at'][:10]}. Read it in Gmail and "
                    f"answer, then python -m outreach.mark answered {x['company_id']}")
    f = r["followups"]
    if f["due"]:
        todo.append(f"{f['due']} follow-up(s) due: python -m outreach.inbox (reads replies first, "
                    "then makes them)")
    if f["waiting"]:
        todo.append(f"{f['waiting']} follow-up mail(s) wait for you: python -m outreach.approve")
    if r["pause"]:
        todo.append(f"Paused ({r['pause']}). Fix the cause, then python -m outreach.send "
                    "--clear-pause (or set PAUSE=false in .env).")
    if r.get("mode_problem"):
        todo.append(f"MODE={r['mode']} is not allowed yet: {r['mode_problem']}. Sending and "
                    "auto-approval stay off until then.")
    if r["stuck"]:
        todo.append(f"Look in your Gmail Sent folder for {len(r['stuck'])} stuck mail(s): "
                    + ", ".join(f"{s['id']} ({s['company']})" for s in r["stuck"])
                    + ". They are never sent again by themselves. After you look: python -m "
                    "outreach.mark was-sent|not-sent MAIL_ID")
    if r["not_ready"]:
        todo.append(f"{r['not_ready']} mail(s) have no resume link: python -m outreach.strategy "
                    "--resume-link URL")
    if r["stale"]:
        todo.append(f"{r['stale']} mail(s) were written with an older resume or strategy: "
                    "press \"Write this mail again\" in Review mails, or python -m outreach.refresh")
    if m.get("passed"):
        todo.append(f"{m['passed']} mail(s) wait for you: python -m outreach.approve")
    if m.get("approved"):
        if r["mode"] == "dry-run":
            todo.append(f"{m['approved']} approved mail(s) wait. MODE is dry-run, so python -m "
                        "outreach.send only writes them to out/outbox/. Change MODE yourself "
                        "when you are ready.")
        else:
            todo.append(f"{m['approved']} approved mail(s) wait for the next send window "
                        "(Mon-Fri, inside your sending window).")
    if r["held"] or r["held_mails"]:
        todo.append("Look at the held companies / mails above; fix one and python -m "
                    "outreach.db release ID STAGE \"note\".")
    if r["sent_today"] and r["rates"]["sent"] and not r["rates"]["replies"]:
        todo.append("Replies and bounces: python -m outreach.inbox. A \"no\" you mark yourself: "
                    "python -m outreach.mark no COMPANY_ID")
    return todo or ["Nothing to do now."]


def render(r: dict) -> str:
    L = [f"MODE: {r['mode']}", "", "Companies per stage:"]
    L += [f"  {k}: {v}" for k, v in sorted(r["stages"].items())] or ["  (none)"]
    L += ["", "Mails per status:"]
    L += [f"  {k}: {v}" for k, v in sorted(r["mails"].items())] or ["  (none)"]
    w = r["warnings"]
    L += ["", f"Warnings on passed / approved mails: {w['red']} RED, {w['yellow']} yellow"]
    if r["held"] or r["held_mails"]:
        L += ["", "Held:"]
        L += [f"  company {h['id']} {h['name']}: {h['reason']}" for h in r["held"]]
        L += [f"  mail {h['id']} ({h['company']}): {h['reason']}" for h in r["held_mails"]]
    rt = r["rates"]
    L += ["", f"Sent today: {r['sent_today']} of {r['limit']} allowed "
          f"(the cap is {send.MAX_PER_DAY} a day)",
          f"Sent in total: {rt['sent']}; bounce rate {rt['bounce_rate']:.0%} "
          f"({rt['bounces']}); reply rate {rt['reply_rate']:.0%} ({rt['replies']} replies or no)"]
    f = r["followups"]
    L += [f"Replies {rt['replies']} (reply or no), bounces {rt['bounces']}; follow-ups: "
          f"{f['due']} due, {f['waiting']} waiting for you, {f['sent']} sent"]
    if r["reply_today"]:
        L += ["", "REPLY TODAY (not answered yet):"]
        L += [f"  {x['company']} (company {x['company_id']}), replied {x['at'][:10]}"
              for x in r["reply_today"]]
    L += ["", f"Pause: {r['pause'] or 'off'}"]
    if r["stuck"]:
        L += ["", "Stuck mails (never sent again by themselves):"]
        L += [f"  mail {s['id']} to {s['email']} ({s['company']}), marked {s['sent_at']}"
              for s in r["stuck"]]
    f = r["fixed_by_hand"]
    L += ["", f"Fixed by hand in the first {FIRST_N}: "
          f"{f['fixed']} of {f['of']} (move on only if 2 or fewer of the first 20)"]
    L += ["", "What you need to do next:"] + [f"  - {t}" for t in r["next"]]
    return "\n".join(L) + "\n"


def main(argv: list[str] | None = None) -> None:
    from outreach.config import ROOT, load_profile, load_settings
    from outreach.log import LOCAL
    from outreach.strategy import StrategyError, load_strategy, profile_version

    settings = load_settings()
    conn = db.connect(settings.db_path)
    db.init_db(conn)
    version = None
    try:
        profile = load_profile(ROOT / "private" / "profile.yaml")
        version = profile_version(profile, load_strategy(ROOT / "private" / "strategy.yaml",
                                                         profile))
    except (StrategyError, FileNotFoundError):
        pass
    print(render(report(conn, settings, datetime.now(LOCAL), version)))


if __name__ == "__main__":
    main()
