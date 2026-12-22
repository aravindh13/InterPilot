"""run.py: one command for the whole pipeline up to written mails (Phase 8).

    python -m outreach.run FILE --source SOURCE     # import FILE, then everything below
    python -m outreach.run                          # continue: whatever waits at each stage
    python -m outreach.run FILE --source S --estimate   # import + clean, then show the tokens

Steps, in order: import (find), clean, read, scout, contact, write. Each step takes whatever
waits at its own stage, so a stop (daily limit, no internet, token limit) loses nothing: run the
same command again and it continues. Importing the same FILE again only finds duplicates.

This file never approves and never sends (a test reads the source for that). Before a run the
database is copied to private/backups/ (newest 7 kept). At the end out/review.md lists every
company that was read, for your hand check (right site? useful sentences? facts true?).
"""

import argparse
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from outreach import clean, contact, db, find, llm, read, scout, write
from outreach.log import IST

KEEP_BACKUPS = 7
UNREAD_SENTENCES = 8            # assumed per company that is not read yet (estimate only)
SENTENCE_CHARS = 220
WRITE_GUESS = 6000              # ponytail: tokens per mail when none can be measured yet
STAGES = ("new", "cleaned", "read", "scouted", "has_contact", "written", "done", "held",
          "dropped")


@dataclass
class RunCtx:
    rules: clean.Rules
    keywords: object                    # compiled regex from read.load_keywords()
    profile: dict
    strategy: object
    wctx: write.WriteCtx
    contact_ctx: contact.Ctx
    scout_model: str = "claude-haiku-5-5"
    provider: str = "anthropic"
    fetcher: read.Fetcher | None = None
    client: object = None               # None while only estimating
    budget: llm.Budget | None = None
    batch: int = scout.BATCH            # companies per Scout call (1 to 5)


def run_all(conn: sqlite3.Connection, ctx: RunCtx, file: Path | None = None,
            source: str | None = None) -> dict:
    """Every step on whatever waits at its stage. A db.Stop (including llm.DailyLimit) goes to
    the caller; what finished stays finished. Never approves, never sends."""
    out = {}
    if file is not None:
        out["import"] = find.import_file(conn, source, file)
    out["clean"] = clean.run(conn, ctx.rules)
    out["read"] = read.run(conn, ctx.keywords, ctx.fetcher)
    out["scout"] = scout.run(conn, ctx.client, ctx.profile, ctx.strategy, ctx.budget,
                             ctx.scout_model, batch=ctx.batch)
    out["contact"] = contact.run(conn, ctx.contact_ctx, ctx.fetcher)
    out["write"] = write.run(conn, ctx.client, ctx.wctx, ctx.budget)
    return out


# ---------------------------------------------------------------- backup, summary

def backup(conn: sqlite3.Connection, folder: Path, now: datetime, keep: int = KEEP_BACKUPS
           ) -> Path:
    """Copy the database with SQLite's backup API; keep the newest `keep` copies."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"tracker-{now:%Y%m%d-%H%M%S}.db"
    dst = sqlite3.connect(path)
    try:
        conn.backup(dst)
    finally:
        dst.close()
    for old in sorted(folder.glob("tracker-*.db"))[:-keep]:
        old.unlink(missing_ok=True)
    return path


def summary(conn: sqlite3.Connection) -> dict:
    n = {r[0]: r[1] for r in conn.execute("SELECT stage, COUNT(*) FROM companies GROUP BY stage")}
    why = {s: [(r[0] or "(no reason)", r[1]) for r in conn.execute(
        "SELECT reason, COUNT(*) FROM companies WHERE stage = ? GROUP BY reason "
        "ORDER BY COUNT(*) DESC, reason LIMIT 5", (s,))] for s in ("dropped", "held")}
    return {"stages": {s: n.get(s, 0) for s in STAGES}, "reasons": why}


def render_summary(s: dict) -> str:
    lines = ["Companies per stage: " + ", ".join(f"{k} {v}" for k, v in s["stages"].items())]
    for stage, rows in s["reasons"].items():
        if rows:
            lines.append(f"Top reasons for {stage}:")
            lines += [f"  {n:>4}  {why}" for why, n in rows]
    return "\n".join(lines)


# ---------------------------------------------------------------- estimate

def estimate(conn: sqlite3.Connection, ctx: RunCtx, used_today: int = 0,
             tpd: int | None = None) -> dict:
    """Companies left and about how many tokens Scout and Writer need. No AI call, no network.
    ponytail: assumes every company that is not dropped reaches the write step (an upper bound)."""
    left = {s: conn.execute("SELECT COUNT(*) FROM companies WHERE stage = ?", (s,)).fetchone()[0]
            for s in ("cleaned", "read", "scouted", "has_contact")}
    read_rows = db.rows_at_stage(conn, "read")
    tokens_scout = scout.estimate(conn, ctx.profile, ctx.strategy, ctx.scout_model,
                                  rows=read_rows, provider=ctx.provider)["tokens"]
    unread = left["cleaned"]
    if unread:
        side = scout.build_side(ctx.profile, ctx.strategy)
        base = len(scout.SYSTEM) + len(side.context())
        per = UNREAD_SENTENCES * SENTENCE_CHARS + 200
        for i in range(0, unread, scout.BATCH):
            k = min(scout.BATCH, unread - i)
            tokens_scout += llm.estimate_tokens(base + k * per, scout.MAX_TOKENS)
    w = write.estimate(conn, ctx.wctx, ctx.provider)
    per_mail = w["typical_tokens"] // w["mails"] if w["mails"] else WRITE_GUESS
    to_write = left["cleaned"] + left["read"] + left["scouted"] + left["has_contact"]
    tokens_write = w["typical_tokens"] + per_mail * (to_write - w["mails"] - len(w["held_before_ai"]))
    total = tokens_scout + tokens_write
    return {"left": left, "scout_tokens": tokens_scout, "write_tokens": max(tokens_write, 0),
            "total": total, "used_today": used_today, "tpd": tpd,
            "over": tpd is not None and used_today + total > tpd}


def render_estimate(e: dict) -> str:
    left = ", ".join(f"{k} {v}" for k, v in e["left"].items())
    t = (f"Companies waiting: {left}\nAbout {e['scout_tokens']} tokens for scout and "
         f"{e['write_tokens']} for write: {e['total']} in all (upper bound).")
    if e["tpd"] is not None:
        t += (f"\nGroq: {e['used_today']} used in the last 24 h, limit {e['tpd']} a day: "
              + ("OVER the daily limit: the run will stop and continue tomorrow."
                 if e["over"] else "fits today."))
    return t


# ---------------------------------------------------------------- review.md

def make_review(conn: sqlite3.Connection, path: Path) -> int:
    """out/review.md: every company that was read (and the ones dropped by score), with what the
    program saw, so you can check site, sentences and facts by hand. Returns how many."""
    rows = conn.execute(
        "SELECT * FROM companies WHERE stage IN ('read','scouted','has_contact','written',"
        "'done','held') OR (stage = 'dropped' AND decided_by = 'score') "
        "ORDER BY COALESCE(score, -1) DESC, id").fetchall()
    out = ["# Review: check by hand before approving", "",
           "Tick the boxes as you go. A wrong site or a false fact means: do not send.", ""]
    for c in rows:
        out += [f"## #{c['id']} {c['name']} ({c['stage']}, score {c['score']}/10)", "",
                f"Site: {c['website'] or c['domain'] or '-'}"
                + (f"  \nWhy: {c['reason']}" if c["reason"] else ""), "", "Sentences:"]
        sents = conn.execute("SELECT url, text FROM sentences WHERE company_id = ? "
                             "ORDER BY score DESC, id LIMIT 8", (c["id"],)).fetchall()
        out += [f"- {s['text']} ({s['url']})" for s in sents] or ["- none"]
        out += ["", "Facts:"]
        facts = conn.execute("SELECT text, quote, url FROM facts WHERE company_id = ? "
                             "ORDER BY id", (c["id"],)).fetchall()
        out += [f"- {f['text']}  \n  quote: \"{f['quote']}\"  \n  {f['url']}" for f in facts] \
            or ["- none"]
        out += ["", "Contact:"]
        people = conn.execute("SELECT id, name, role, email, source_url, found_by FROM contacts "
                              "WHERE company_id = ? ORDER BY rank", (c["id"],)).fetchall()
        out += [f"- {p['name'] or '(no name)'}, {p['role'] or 'no role'}, {p['email']} "
                f"(found by {p['found_by']}: {p['source_url']})" for p in people] or ["- none"]
        for p in people:
            for m in conn.execute("SELECT subject, body, status, warnings, cv_version, check_json FROM mails WHERE "
                                  "contact_id = ? AND kind = 'first'", (p["id"],)):
                out += ["", f"Mail to {p['email']} ({m['status']}):", f"Subject: {m['subject']}",
                        "", *[f"> {line}" for line in m["body"].splitlines()]]
                pitch = json.loads(m["check_json"] or "{}").get("project")
                out += ["", f"Field: {m['cv_version']}  ", f"Pitch used: {pitch}", "", "Warnings:"]
                out += [f"- {w}" for w in json.loads(m["warnings"] or "[]")] or ["- none"]
        out += ["", "- [ ] right site", "- [ ] useful sentences", "- [ ] facts true", ""]
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(out), encoding="utf-8")
    return len(rows)


# ---------------------------------------------------------------- command line

def build_ctx(settings, conn: sqlite3.Connection, with_client: bool) -> RunCtx:
    from outreach import pitches
    from outreach.config import ROOT, load_profile
    from outreach.strategy import load_strategy

    profile = load_profile(ROOT / "private" / "profile.yaml")
    strategy = load_strategy(ROOT / "private" / "strategy.yaml", profile)
    pt = pitches.load_pitches(ROOT / "private" / "pitches.yaml")
    samples = write.load_samples(ROOT / "samples")
    if not samples:
        raise FileNotFoundError("no sample mails in samples/")
    wctx = write.WriteCtx(profile, strategy, samples, pt, settings.writer_model,
                          settings.checker_model, ROOT / "out" / "previews")
    rules = clean.load_rules(settings.region, ROOT / "private" / "profile.yaml",
                             ROOT / "private" / "contacted.csv")
    ctx = RunCtx(rules, read.load_keywords(), profile, strategy, wctx, contact.load_ctx(),
                 settings.scout_model, settings.scout_provider,
                 batch=scout.default_batch(settings.scout_provider))
    if with_client:     # every provider is checked here, before any backup or stage move
        clients = llm.agent_providers(settings, conn)
        ctx.client = clients["scout"]
        wctx.writer_client, wctx.checker_client = clients["writer"], clients["checker"]
        ctx.budget = llm.Budget(settings.max_tokens_per_run)
    return ctx


def main(argv: list[str] | None = None) -> None:
    import sys

    from outreach.config import ROOT, load_settings
    from outreach.log import log
    from outreach.pitches import PitchError
    from outreach.strategy import StrategyError

    sys.stdout.reconfigure(errors="replace")
    p = argparse.ArgumentParser(prog="python -m outreach.run")
    p.add_argument("file", nargs="?", type=Path, help="import this file first (optional)")
    p.add_argument("--source", choices=sorted(find.MAPPINGS), help="needed with FILE")
    p.add_argument("--batch", type=int, default=None, choices=range(1, scout.BATCH + 1),
                   help="companies per Scout call (1-5, default 5, 1 with LM Studio); smaller "
                        "uses fewer tokens a minute")
    p.add_argument("--estimate", action="store_true",
                   help="import and clean, then show the tokens; no website visit, no AI call")
    args = p.parse_args(argv)
    if args.file and not args.source:
        p.error("--source is needed with FILE")
    if args.file and not args.file.exists():
        print(f"stopped: {args.file} does not exist (nothing changed)")
        return

    settings = load_settings()
    out_dir = settings.db_path.parent
    now = datetime.now(IST)
    lock = out_dir / "run.lock"
    if not db.acquire_lock(lock, now):
        print(f"stopped: another run is going ({lock.name}); if none is, delete {lock}")
        return
    try:
        conn = db.connect(settings.db_path)
        db.init_db(conn)
        try:
            ctx = build_ctx(settings, conn, with_client=not args.estimate)
            ctx.batch = args.batch or ctx.batch
        except (StrategyError, PitchError, FileNotFoundError, db.Stop) as e:
            print(f"stopped: {e}")
            return
        if args.estimate:
            if args.file:
                print(f"import: {find.import_file(conn, args.source, args.file)}")
            print(f"clean: {clean.run(conn, ctx.rules)}")
            used = 0
            groq = "groq" in (settings.scout_provider, settings.writer_provider,
                              settings.checker_provider)
            if groq:
                u = llm.usage_db(settings.usage_db_path)
                used = u.execute("SELECT COALESCE(SUM(tokens), 0) FROM llm_usage WHERE "
                                 "provider = 'groq' AND at > ?",
                                 (now.timestamp() - 86_400,)).fetchone()[0]
            print(render_estimate(estimate(
                conn, ctx, used, settings.groq_tpd if groq else None)))
            return
        print(f"backup: {backup(conn, ROOT / 'private' / 'backups', now)}")
        try:
            res = run_all(conn, ctx, args.file, args.source)
            print("finished: " + "; ".join(f"{k} {v}" for k, v in res.items()
                                           if k != "write") + f"; write {res['write']['moved']}"
                  f" written, {res['write']['held']} held")
        except db.Stop as e:
            print(f"stopped: {e}\nRun the same command again (tomorrow, for a daily limit): "
                  "it continues where it stopped.")
            log("run_stopped", path=settings.log_path, why=str(e))
        print(render_summary(summary(conn)))
        n = make_review(conn, out_dir / "review.md")
        print(f"{n} companies in {out_dir / 'review.md'}: check them by hand before approving.")
        log("run", path=settings.log_path, **summary(conn)["stages"])
    finally:
        db.unlock(lock)


if __name__ == "__main__":
    main()
