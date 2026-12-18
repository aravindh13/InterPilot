"""Score companies again after the resume or strategy.yaml changed.

    python -m outreach.refresh

Picks only Scout decisions made with an older profile version: 'scouted' companies, and
'held' / 'dropped' ones whose decision came from the score (decided_by = 'score').
Also 'has_contact' companies that have no mail yet (their contacts are kept; contact.py
checks them again). Never touches rule drops or rule holds, companies in contacted.csv,
companies with any mail, or anything past has_contact. Uses saved pages only
(no website visits), shows the count and tokens, and asks before spending anything.
"""

import csv
import sqlite3
from pathlib import Path

from outreach import db, llm, read, scout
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


def plan_refresh(conn: sqlite3.Connection, profile: dict, strategy: Strategy,
                 contacted_path: Path | None = None,
                 model: str = "claude-haiku-5-5", provider: str = "anthropic") -> dict:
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
    names, domains = _contacted(contacted_path)
    rows = [r for r in rows
            if norm_name(r["name"]) not in names and site_key(r["domain"]) not in domains]
    if not rows:
        return {"ids": [], "tokens": 0, "version": version}
    est = scout.estimate(conn, profile, strategy, model, rows=rows, provider=provider)
    return {"ids": [r["id"] for r in rows], "tokens": est["tokens"], "version": version}


def apply_refresh(conn: sqlite3.Connection, ids: list[int], client, profile: dict,
                  strategy: Strategy, keywords, budget: llm.Budget,
                  model: str = "claude-haiku-5-5") -> dict[str, int]:
    """Only after Aravind said yes. Sentences again from saved pages, then Scout."""
    if not ids:
        return {"moved": 0, "dropped": 0, "held": 0}
    read.repick(conn, keywords)
    for cid in ids:
        db.reopen_for_rescore(conn, cid, "refresh: resume or strategy changed")
    return scout.run(conn, client, profile, strategy, budget, model, ids=set(ids))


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
    plan = plan_refresh(conn, profile, strategy, ROOT / "private" / "contacted.csv",
                        settings.scout_model, settings.llm_provider)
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
        client = llm.make_provider(settings, conn)
        counts = apply_refresh(conn, plan["ids"], client, profile, strategy, keywords, budget,
                               settings.scout_model)
    except db.Stop as e:
        print(f"stopped: {e}. Companies not yet scored wait at 'read'; "
              "run python -m outreach.scout later.")
        log("refresh_stopped", path=settings.log_path, why=str(e), tokens_used=budget.used)
        return
    print(f"scouted {counts['moved']}, held {counts['held']}, dropped {counts['dropped']}; "
          f"{budget.used} tokens")
    log("refresh", path=settings.log_path, **counts, tokens_used=budget.used)


if __name__ == "__main__":
    main()
