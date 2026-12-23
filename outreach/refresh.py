"""Score companies again after the resume or strategy.yaml changed.

    python -m outreach.refresh

Picks only Scout decisions made with an older profile version: 'scouted' companies, and
'held' / 'dropped' ones whose decision came from the score (decided_by = 'score').
Also 'has_contact' companies that have no mail yet (their contacts are kept; contact.py
checks them again), and companies whose unsent mail (drafted, passed, held, approved) was
written with an older version: that mail is replaced (deleted, logged) and written again.
Never touches rule drops or rule holds, companies in contacted.csv, or any company with a
mail that is sending, sent, stuck, rejected or cancelled. Uses saved pages only (no website
visits), shows the count and tokens, and asks before spending anything.
"""

import csv
import sqlite3
from pathlib import Path

from outreach import db, llm, read, scout, write
from outreach.clean import make_rules
from outreach.find import norm_name, site_key
from outreach.strategy import Strategy, profile_version

_SENT = ("sending", "sent", "stuck")


def _contacted(path: Path | None):
    if path is None or not Path(path).exists():
        return frozenset(), frozenset()
    with open(path, encoding="utf-8-sig", newline="") as f:
        rules = make_rules([], [], list(csv.DictReader(f)))
    return rules.contacted_names, rules.contacted_domains


def _old_mail(conn: sqlite3.Connection, row, version: str) -> bool:
    """A written company (or one held by write.py) whose mails were never sent and were made
    with an older version (no mail: the Scout version decides)."""
    mails = conn.execute("SELECT m.status, m.profile_version FROM mails m JOIN contacts c "
                         "ON m.contact_id = c.id WHERE c.company_id = ?", (row["id"],)).fetchall()
    if any(m["status"] not in db.UNSENT for m in mails):
        return False
    if mails:
        return any(m["profile_version"] != version for m in mails)
    return row["profile_version"] is not None and row["profile_version"] != version


def plan_refresh(conn: sqlite3.Connection, profile: dict, strategy: Strategy,
                 contacted_path: Path | None = None,
                 model: str = "claude-haiku-5-5", provider: str = "anthropic",
                 wctx: "write.WriteCtx | None" = None) -> dict:
    """Which companies would be scored again, and about how many tokens. Changes nothing."""
    version = profile_version(profile, strategy)
    rows = conn.execute(
        "SELECT * FROM companies WHERE profile_version IS NOT NULL AND profile_version != ? "
        "AND (stage = 'scouted' OR (stage IN ('held', 'dropped') AND decided_by = 'score') "
        "OR (stage = 'has_contact' AND id NOT IN (SELECT c.company_id FROM contacts c "
        "JOIN mails m ON m.contact_id = c.id))) "
        "AND id NOT IN (SELECT c.company_id FROM contacts c JOIN mails m "
        f"ON m.contact_id = c.id WHERE m.status IN ({','.join('?' * len(_SENT))})) "
        "ORDER BY id", (version, *_SENT)).fetchall()
    rows += [r for r in conn.execute("SELECT * FROM companies WHERE stage = 'written' OR "
                                     "(stage = 'held' AND decided_by = 'write') ORDER BY id")
             if _old_mail(conn, r, version)]
    rows.sort(key=lambda r: r["id"])
    names, domains = _contacted(contacted_path)
    rows = [r for r in rows
            if norm_name(r["name"]) not in names and site_key(r["domain"]) not in domains]
    if not rows:
        return {"ids": [], "tokens": 0, "version": version}
    est = scout.estimate(conn, profile, strategy, model, rows=rows, provider=provider)
    tokens = est["tokens"]
    if wctx is not None:  # companies with a contact get a new mail too
        with_contact = [r["id"] for r in rows if write.rank1(conn, r["id"]) is not None]
        tokens += write.estimate(conn, wctx, provider, preview_ids=with_contact)["typical_tokens"]
    return {"ids": [r["id"] for r in rows], "tokens": tokens, "version": version}


def apply_refresh(conn: sqlite3.Connection, ids: list[int], client, profile: dict,
                  strategy: Strategy, keywords, budget: llm.Budget,
                  model: str = "claude-haiku-5-5", cctx=None,
                  wctx: "write.WriteCtx | None" = None) -> dict:
    """Only after Aravind said yes. Sentences again from saved pages, then Scout. With cctx
    and wctx, companies that already had a contact get it back (no website visit) and a new
    mail. The replaced unsent mails are returned so main() can log them."""
    if not ids:
        return {"moved": 0, "dropped": 0, "held": 0, "replaced": [], "written": None}
    read.repick(conn, keywords)
    replaced = []
    for cid in ids:
        replaced += db.reopen_for_rescore(conn, cid, "refresh: resume or strategy changed")
    counts = scout.run(conn, client, profile, strategy, budget, model, ids=set(ids))
    written = None
    if cctx is not None and wctx is not None:
        again = {cid for cid in ids if write.rank1(conn, cid) is not None}
        if again:
            from outreach import contact
            contact.run(conn, cctx, ids=again)   # existing contacts: kept, no fetch
            written = write.run(conn, client, wctx, budget, ids=again)
    return {**counts, "replaced": replaced, "written": written}


def main(argv: list[str] | None = None) -> None:
    from outreach.config import ROOT, load_profile, load_settings
    from outreach.log import log
    from outreach.strategy import StrategyError, load_strategy

    settings = load_settings()
    try:
        profile = load_profile(ROOT / "private" / "profile.yaml")
        strategy = load_strategy(ROOT / "private" / "strategy.yaml", profile)
        keywords = read.load_keywords()
    except (StrategyError, FileNotFoundError) as e:
        print(f"stopped: {e}")
        return
    conn = db.connect(settings.db_path)
    db.init_db(conn)
    from outreach import contact
    from outreach import pitches
    try:
        pt = pitches.load_pitches(ROOT / "private" / "pitches.yaml")
    except pitches.PitchError as e:
        print(f"stopped: {e}")
        return
    wctx = write.WriteCtx(profile, strategy, write.load_samples(ROOT / "samples"), pt,
                          settings.writer_model, settings.checker_model, sign=settings)
    plan = plan_refresh(conn, profile, strategy, ROOT / "private" / "contacted.csv",
                        settings.scout_model, settings.scout_provider, wctx)
    if not plan["ids"]:
        print("nothing to refresh: every score uses the current resume and strategy (0 tokens)")
        return
    print(f"{len(plan['ids'])} companies were scored with an older resume or strategy. "
          f"Scoring them again needs about {plan['tokens']} tokens "
          f"(limit {settings.max_tokens_per_run}).")
    if input("Score them again? [y/N] ").strip().lower() not in ("y", "yes"):
        print("nothing changed")
        return
    budget = llm.Budget(settings.max_tokens_per_run)
    try:
        clients = llm.agent_providers(settings, conn)
        client = clients["scout"]
        wctx.writer_client, wctx.checker_client = clients["writer"], clients["checker"]
        counts = apply_refresh(conn, plan["ids"], client, profile, strategy, keywords, budget,
                               settings.scout_model, contact.load_ctx(), wctx)
    except db.Stop as e:
        print(f"stopped: {e}. Companies not yet scored wait at 'read'; "
              "run python -m outreach.scout later.")
        log("refresh_stopped", path=settings.log_path, why=str(e), tokens_used=budget.used)
        return
    for m in counts["replaced"]:
        log("refresh_replaced_mail", path=settings.log_path, mail_id=m["id"],
            status=m["status"], subject=m["subject"], body=m["body"],
            old_version=m["profile_version"], was_approved=m["status"] == "approved")
    w = counts["written"] or {"moved": 0, "held": 0}
    print(f"scouted {counts['moved']}, held {counts['held']}, dropped {counts['dropped']}; "
          f"{len(counts['replaced'])} unsent mails replaced; mails passed {w['moved']}, "
          f"held {w['held']}; {budget.used} tokens")
    if n := sum(m["status"] == "approved" for m in counts["replaced"]):
        print(f"{n} of the replaced mails were approved: they need your approval again")
    log("refresh", path=settings.log_path, moved=counts["moved"], held=counts["held"],
        dropped=counts["dropped"], replaced=len(counts["replaced"]),
        mails_passed=w["moved"], mails_held=w["held"], tokens_used=budget.used)


if __name__ == "__main__":
    main()
