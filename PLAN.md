# Safety gaps, then Phase 8 run.py

## Context
Phase 7 is committed (1e41a7f, 574 tests). Before Phase 7B, Aravind wants 4 safety gaps closed
(Part A, own commit), then `outreach/run.py` (Part B, own commit). Then check
`private/companies.csv`: it does NOT exist today (checked), so the session ends by saying so.
Phase 8 stays unticked until his hand check.

## Scope of this session
Only: save this whole plan as `d:\project\InternPilot\PLAN.md`, then stop. No code, no commit.
Aravind builds Part A and Part B himself from PLAN.md.

## Part A - safety (commit "Safety: one database, sent log, stuck mails")

All in `outreach/send.py` unless named. Main work in functions; only `main()` prints.

1. **One database.** `real_db_problem(conn)`: path from `PRAGMA database_list` must resolve to
   `ROOT/out/tracker.db`. Checked in `run()` right after the dry-run branch, so dry-run on a
   copy still works; any other mode on another file stops with a clear reason. Tests pass
   `real_db=` (path) to `run()` so a tmp DB can stand in.
2. **Sent log** `private/sent_log.csv` (git-ignored with `private/`). Columns: `time, company,
   domain, email_hash (sha256 of lower email), mail_id, result`. Helpers `read_log(path)`,
   `log_line(path, row)`, `set_result(path, mail_id, result)` (rewrite via tmp + replace).
   - Per mail, after `mail_problem`: refuse if the email hash or company domain is in the log
     with result `sending/sent/stuck` ("already in the sent log"). A new database cannot
     bypass it.
   - Order: check log -> `claim()` -> log line `sending` -> Gmail -> `sent` (or `stuck`;
     429 -> `not-sent`). Log line write fails -> mail back to `approved`, stop. Update after
     Gmail fails -> mail stays `sent` in DB, pause set, stop. Log unreadable -> stop before any
     mail. dry-run reads it (if present) only to say "would be skipped".
   - `run(..., sent_log=ROOT/"private"/"sent_log.csv")` parameter; tests use tmp.
3. **Stuck mails** in `outreach/mark.py`: `python -m outreach.mark was-sent|not-sent MAIL_ID`.
   `resolve(conn, mail_id, sent: bool, log_path)`: only a `stuck` mail. was-sent -> `sent`
   (log result `sent`); not-sent -> `passed`, hash cleared (needs approval again), log
   `not-sent`. The "only send.py can send" test gets one allowed line: mark.py's
   `status = 'sent' ... WHERE ... status = 'stuck'`.
4. **Mode gate** `mode_problem(conn, mode)` in send.py: `semi` needs 20 mails `sent` with at most
   2 of the first 20 sent `fixed_by_hand`; `auto` needs that plus 50 sent in all. Message says
   what is missing ("12 of 20 sent in review"). Checked in `run()` (stop) and in
   `approve.auto_approve` (approves nothing). `# ponytail:` the first 20 sent count as the
   review ones; no per-mail mode column.
- Lock helpers `acquire/unlock` move to `db.py` (`db.acquire_lock`, `db.unlock`) so run.py can
  share them without importing send.py.
- Tests in `test_send.py` / `test_approve.py`: other DB refused outside dry-run and fine in
  dry-run; log blocks same email and same domain on a fresh DB; unreadable / unwritable log
  stops with no Gmail call; log line written before Gmail (FakeGmail `on_send` reads it);
  was-sent / not-sent incl. refusing a non-stuck mail; semi/auto gates incl. 3 fixed by hand.
- Docs: SYSTEM_DESIGN 3.5 "As built" lines, status.py shows the mode gate in "next steps".

## Part B - `outreach/run.py` (commit "Phase 8: run.py")
`python -m outreach.run [FILE --source S] [--estimate]` (FILE optional: no FILE = continue).
- `run_all(conn, ctx, file=None, source=None) -> dict`: `find.import_file`, `clean.run`,
  `read.run`, `scout.run`, `contact.run`, `write.run`, in that order, each on whatever waits at
  its stage. Never approves or sends (covered by the existing source-scan test).
  ctx = rules, keywords, fetcher, client, profile, strategy, budget, models, contact ctx, wctx.
- Stop / continue: every step already resumes by stage; `db.Stop` (incl. `llm.DailyLimit`)
  ends the run with "run the same command again (tomorrow, for the daily limit); it
  continues". Re-importing the same FILE only finds duplicates.
- Lock `out/run.lock` via `db.acquire_lock`. Backup first: `sqlite3` backup API to
  `private/backups/tracker-YYYYmmdd-HHMMSS.db`, keep newest 7 (SYSTEM_DESIGN 4.2).
- `--estimate`: imports and cleans (local, no network, no AI), then prints companies left and
  Groq tokens = `scout.estimate` per company (8 sentences assumed for unread ones) + write
  estimate per company, against `groq_tpd` and today's use; no read, no AI call.
- End: counts per stage and the top 5 reasons for `dropped` and `held` (GROUP BY reason).
- `make_review(conn, path=out/review.md)`: every company past `cleaned` (plus dropped by score):
  site, top 8 sentences with URLs, score, facts with quote + URL, contact + source, full mail,
  warnings, and `- [ ] right site`, `- [ ] useful sentences`, `- [ ] facts true`.
- Tests `test_run.py`, no network: steps monkeypatched to fakes -> order, a Stop mid-way then a
  rerun continues, second run refused by the lock, backup kept at 7, estimate makes no AI call,
  stage/reason summary, review.md content from a seeded DB.
- Docs: PHASES Phase 8 note "run.py built, waiting for the hand check" (not ticked), CLAUDE.md.

Skipped: search words from strategy.yaml for Outscraper / Apify (no search API code yet; add
with Phase 8 search). `run_today()` for 7B reuses `run_all`.

## Verification
- `.venv/Scripts/python -m pytest -q` green after each part; show output.
- Two commits with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- `private/companies.csv` missing -> stop and tell Aravind (no estimate, no run).
