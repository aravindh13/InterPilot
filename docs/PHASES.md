# Phase by phase build

One phase = one new Claude Code chat. Do not start the next phase until the current
"Done when" is true. Details: `SYSTEM_DESIGN.md`, `AGENT_SPECS.md`. R-numbers: `PRD.md`.

Add this line to the end of every prompt:
> Follow CLAUDE.md. Build only this phase. Run the tests, show me the result, then
> tick the phase in docs/PHASES.md and stop.

From Phase 4 on, put each step's main work in functions that take a database
connection and return results (counts, rows, reasons). Only `main()` prints or asks
for input. The dashboard (Phase 7B) calls the same functions, so it has no rules of
its own.

- [ ] **Phase 0 - Setup** (no pipeline code) - full steps in `PHASE_0.md`
  - Tools: Python 3.11+, Git, Claude Code all answer `--version`
  - Project: `.venv` made, `.env` copied from `.env.example`, `git init`, first commit
  - Profile: no important `TODO` left in `private/profile.yaml`
  - Samples: 3 mails in `samples/`; resume PDF in `private/`
  - Later accounts: Anthropic key (Phase 4), Outscraper (8), Gmail API (9)
  - Done when: `git status` does not show `.env` or `private/`, and MODE is `dry-run`
  - Prompt: Check Phase 0 from docs/PHASES.md. List what is missing as a short checklist. Do not print any key and do not write pipeline code.

- [x] **Phase 1 - Foundation** (R12, R13) - done 17 Dec 2026, 32 tests pass
  - Build: `config.py`, `db.py`, `schemas.py`, logging, `pytest` setup
  - Done when: tests pass offline with no keys; `tracker.db` has every table
  - Prompt: Build Phase 1 from docs/PHASES.md using SYSTEM_DESIGN.md 3.1-3.3 and the models in AGENT_SPECS.md.

- [x] **Phase 2 - Find and clean** (R1, R2) - done 17 Dec 2026, 104 tests pass
  - Build: `find.py`, `clean.py`, 3 small sample files, one per source
  - Done when: all 3 files import, no duplicate domains, every drop has a reason
  - Prompt: Build Phase 2 from docs/PHASES.md. Use fake companies for the samples and test every Round 1 rule in CONTEXT.md.

- [x] **Phase 3 - Read websites** (R3, R4) - done 17 Dec 2026, 155 tests pass, live check 5/5
  - Build: `read.py`: robots.txt, slow requests, page checks, sentence picker
  - Done when: tests pass on saved HTML; 5 real sites give useful sentences
  - Prompt: Build Phase 3 from docs/PHASES.md using SYSTEM_DESIGN.md 3.6. Test with saved HTML pages, no network.

- [x] **Phase 3B - Strategy follows resume** - done 17 Dec 2026, 185 tests pass
  - Built: `strategy.py`, `private/strategy.yaml` (3 fields, by hand), keywords in `read.py` from the strategy, `read --repick`, `field_fit`, `best_field`, `cv_version` as a field id
  - Done when: different strategies pick different sentences from the same saved page; a field with no supporting project is refused; a file that sets a safety rule is refused

- [x] **Phase 4 - Scout** (R5) - done 18 Dec 2026, 296 tests pass; live check on Groq `openai/gpt-oss-120b` approved by Aravind (batch 5 and single 5: 4 of 5 decisions agree)
  - Build: `llm.py` (cache, retry, token log), `scout.py`, quote check, final score; the Strategy AI step that writes `strategy.yaml` from `allowed_profile` (same checks as `strategy.py`)
  - Scout scores against the fields in `strategy.yaml` and returns `field_fit` (not `ai_product`) and `best_field`. The cache key uses a profile version that covers both `profile.yaml` and `strategy.yaml`
  - Done when: a fake quote is dropped; bad JSON is held; a rerun makes 0 new AI calls
  - Prompt: Build Phase 4 from docs/PHASES.md using SYSTEM_DESIGN.md 3.4 and AGENT_SPECS.md. Use a fake AI client in tests.

- [x] **Phase 5 - Contacts** (R6) - done 18 Dec 2026, 344 tests pass; live check on the 5 sample companies: 1 contact (RevRag, source page 200), 4 held with reasons
  - Build: `contact.py`: site and job post emails, optional Skrapp, source URL, max 2
  - Roles: the matched field's `contact_roles` from `strategy.yaml`, then company size
  - Done when: each email has a source URL; no verified contact means held
  - Prompt: Build Phase 5 from docs/PHASES.md. Skrapp must be optional and off when its key is empty.

- [x] **Phase 6 - Writer and Checker** (R7) - built 18 Dec 2026, hard_part line added 19 Dec 2026, simpler rules and warnings 19 Dec 2026, "Checker warns, code holds" 19 Dec 2026, 536 tests pass; approved by Aravind
  - Build: `write.py`, `check.py`, code checks, one-fix loop
  - Built: fixed pitch (`private/pitches.yaml`, checked against profile.yaml) and the AI writes only a topic, the opener and 3 hard_part options; code drops options that break a safety rule, the Checker keeps the true ones (exact proof) and picks one; code builds the subject, the mail and the LinkedIn note; only code safety rules hold; every other doubt passes as a RED (truth) or yellow (style) warning that waits for Aravind in semi and auto mode; status decides the verb (TODO = not used); code adds resume link, opt-out line, name and phone; `not_ready` blocks approval in the database; `--preview` writes only to `out/previews/`; refresh replaces unsent mails from an old version
  - Writer uses the matched field's mail angle, demo offer and projects; `cv_version` must be a field id. Sample mails guide tone only, never content
  - Done when: a false claim is caught; a second failure is held; every mail is under 120 words
  - Prompt: Build Phase 6 from docs/PHASES.md using AGENT_SPECS.md. Test a mail with a false claim and one with a claim missing from the claims list.

- [x] **Phase 7 - Approve and dry-run send** (R8-R11) - done 20 Dec 2026, 574 tests pass; dry run on a RevRag copy (approve, outbox file, status); no Gmail connected
  - Build: `approve.py`, `send.py`, `status.py`, mark reply / no / bounce, `PAUSE`
  - Done when: dry-run sends nothing; a `sending` mail is never resent; only `send.py` can send
  - A `passed` mail with `warnings` (RED or yellow doubts left after the Writer's fix) is shown to Aravind with its warnings and never becomes `approved` by itself in `semi` or `auto` mode (test)
  - Prompt: Build Phase 7 from docs/PHASES.md using SYSTEM_DESIGN.md 3.2 and 3.5. Use a fake Gmail client. Do not connect real Gmail.

- [ ] **Phase 7B - Dashboard** (R14) - needs Phase 7
  - Build: `outreach/dashboard/` (FastAPI, Jinja, HTMX, no build step) with Home, Review mails, Companies, My profile and Results; `run_today()` in `run.py` with its lock, stop and continue; PAUSE on every screen; `resume.py` and resume upload on Home (SYSTEM_DESIGN.md 3.10): the profile changes and the new strategy on one page with one Save, then strategy, sentences, scores and unsent mails in that order after the token estimate; any failed step puts the old version back
  - Done when: tests pass for each R14 check (other Host or other-site change refused, approve never sends, edit removes approval and rechecks, a second "Run today" refused, PAUSE stops before the next company, keys shown only as set / missing, `<script>` in website text shown as text) and for each 3.10 resume check (no overwrite, no-text PDF refused, no email / phone / address sent to the AI, unproven suggestion dropped, targets only in `target_not_achieved`, backup and Undo, refresh only on Yes, upload never changes the resume link); Aravind reviews 5 test mails with A, E, R on his laptop, and uploads his resume and approves the changes he wants
  - Status: built 23 Dec 2026 (`python -m outreach.dashboard`, http://127.0.0.1:8765). Tests pass for every R14 and 3.10 check in the list above (`test_dashboard.py`, `test_resume.py`); not ticked until Aravind's hand check is done. Differences from the design: the new strategy is made in refresh step 1 after Save and Yes (not previewed on the review page); the resume link is shown, and changed with `python -m outreach.strategy --resume-link`, not on Home; refresh steps 3 and 4 are one `refresh.apply_refresh` call; no "clear old lock" button (a lock over 3 h old clears itself).
  - Prompt: Build Phase 7B from docs/PHASES.md using SYSTEM_DESIGN.md 3.9 and 3.10. Use a fake AI client for the resume tests. Reuse the step functions and add no rules in the dashboard. Bind to 127.0.0.1 only. Test with FastAPI's TestClient and a temporary database.

- [x] **Phase 8 - Full run on 20 real companies**
  - Build: the `run.py` command (its `run_today()` comes from 7B), then run all steps in dry-run
  - Search words for Outscraper / Apify come from `strategy.yaml`, not from fixed text
  - Status: `run.py` built (`python -m outreach.run [FILE --source S] [--estimate]`, writes out/review.md); hand check done on 22 Dec 2026: the 6 mails that passed were checked by hand and are right and true (67 Google Maps companies, 15 with a contact, 11 mails written; the rest dropped, held or rejected). Search words from `strategy.yaml` are not built yet (no search API code).
  - Done when: checked by hand: right website 20/20, useful sentences 18+/20, true facts 20/20
  - Prompt: Build run.py for Phase 8, run 20 real companies in dry-run, and make out/review.md showing each company's site, sentences, facts with URLs, score and mail for me to check.

- [ ] **Phase 9 - Real sending, `review` mode** - needs Gmail and resume link
  - Build: Gmail login. Send 1 test mail to your own address, then 5 a day
  - Done when: 20 real mails sent; 2 or fewer fixed by hand; no Gmail warning
  - Prompt: Start Phase 9 from docs/PHASES.md. Guide me through Gmail setup and send one test mail to my own address only. Do not mail any company until I say so.

- [ ] **Phase 10 - Improve (Version 2)** - after 50 sent mails
  - Build: follow-ups, `inbox.py`, Reply Reader, Coach, README with real numbers
  - Status: 10A built (`python -m outreach.inbox`, follow-ups, status); not tried on real mail yet. Reply Reader and Coach are not built (README: Phase 11).
  - Done when: replies are found automatically; the first reply rate is measured
  - Prompt: Plan Phase 10 from docs/PHASES.md using my real results, then build follow-ups first.

- [ ] **Phase 11 - One button, and a product anyone can use**
  - Build: "Start my day", "Find companies", Auto-send, `start.bat`; Settings and Setup pages; LinkedIn and GitHub signature; nothing personal in code; README, privacy scan, clean public copy
  - Status: built 24 Dec 2026, tests pass with fakes, every page looked at in a browser with invented data. Not tried yet: a real Google Maps block, a real Auto-send task, the new prompts with a real AI. Ticked after Aravind's hand check
  - Done when: `start.bat` opens the dashboard; "Start my day" ends at mails to review; a new signature looks right; Auto-send shows its next run
  - Public copy: `python scripts/export_public.py NEW_FOLDER`
