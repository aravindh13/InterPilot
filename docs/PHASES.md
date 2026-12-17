# Phase by phase build

One phase = one new Claude Code chat. Do not start the next phase until the current
"Done when" is true. Details: `SYSTEM_DESIGN.md`, `AGENT_SPECS.md`. R-numbers: `PRD.md`.

Add this line to the end of every prompt:
> Follow CLAUDE.md. Build only this phase. Run the tests, show me the result, then
> tick the phase in docs/PHASES.md and stop.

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

- [ ] **Phase 4 - Scout** (R5) - needs the AI key for real runs
  - Build: `llm.py` (cache, retry, token log), `scout.py`, quote check, final score
  - Done when: a fake quote is dropped; bad JSON is held; a rerun makes 0 new AI calls
  - Prompt: Build Phase 4 from docs/PHASES.md using SYSTEM_DESIGN.md 3.4 and AGENT_SPECS.md. Use a fake AI client in tests.

- [ ] **Phase 5 - Contacts** (R6)
  - Build: `contact.py`: site and job post emails, optional Skrapp, source URL, max 2
  - Done when: each email has a source URL; no verified contact means held
  - Prompt: Build Phase 5 from docs/PHASES.md. Skrapp must be optional and off when its key is empty.

- [ ] **Phase 6 - Writer and Checker** (R7) - needs profile.yaml and 3 samples
  - Build: `write.py`, `check.py`, code checks, one-fix loop
  - Done when: a false claim is caught; a second failure is held; every mail is under 120 words
  - Prompt: Build Phase 6 from docs/PHASES.md using AGENT_SPECS.md. Test a mail with a false claim and one with a claim missing from the claims list.

- [ ] **Phase 7 - Approve and dry-run send** (R8-R11)
  - Build: `approve.py`, `send.py`, `status.py`, mark reply / no / bounce, `PAUSE`
  - Done when: dry-run sends nothing; a `sending` mail is never resent; only `send.py` can send
  - Prompt: Build Phase 7 from docs/PHASES.md using SYSTEM_DESIGN.md 3.2 and 3.5. Use a fake Gmail client. Do not connect real Gmail.

- [ ] **Phase 8 - Full run on 20 real companies**
  - Build: `run.py`, then run all steps in dry-run
  - Done when: checked by hand: right website 20/20, useful sentences 18+/20, true facts 20/20
  - Prompt: Build run.py for Phase 8, run 20 real companies in dry-run, and make out/review.md showing each company's site, sentences, facts with URLs, score and mail for me to check.

- [ ] **Phase 9 - Real sending, `review` mode** - needs Gmail and resume link
  - Build: Gmail login. Send 1 test mail to your own address, then 5 a day
  - Done when: 20 real mails sent; 2 or fewer fixed by hand; no Gmail warning
  - Prompt: Start Phase 9 from docs/PHASES.md. Guide me through Gmail setup and send one test mail to my own address only. Do not mail any company until I say so.

- [ ] **Phase 10 - Improve (Version 2)** - after 50 sent mails
  - Build: follow-ups, `inbox.py`, Reply Reader, Coach, README with real numbers
  - Done when: replies are found automatically; the first reply rate is measured
  - Prompt: Plan Phase 10 from docs/PHASES.md using my real results, then build follow-ups first.
