# System design

Written 17 Dec 2026, before any code. Covers how the parts fit together: storage,
states, crash recovery, sending safety and trust boundaries. Agent prompts and
Pydantic models are in `AGENT_SPECS.md`; reasons are in `CONTEXT.md`.

## 1. Requirements

**Does**
- Import companies, filter them, read their public pages, score them.
- Write one fact-checked cold email per chosen contact, plus a LinkedIn note.
- Aravind approves. `send.py` sends from his Gmail with limits. One follow-up.
- Track everything so a run can stop and continue at any time.

**Must be**
- Safe before fast: never send twice, never send without passing every guard.
- Cheap: about 77k tokens per 100 companies (a guess, not measured).
- Easy to fix by hand: one file of data you can open and read.

**Constraints**
- One person, one laptop (Windows), Python. No server, no cloud jobs.
- Small numbers: a few hundred companies, at most 25 mails a day.
- The 10 rules in `CLAUDE.md`.

**Assumptions (change them if wrong)**
- "Max 25 in total" means 25 mails a day, new mails plus follow-ups.
- The 2nd person at a company is mailed only after the 1st person's follow-up got
  no answer. Never two people at the same time.
- The bounce stop (over 5%) counts from the first bounce. With few mails, one
  bounce stops sending. That is on purpose.

## 2. High-level design

One Python package, one SQLite file, one command per step. No queue, no worker,
no web server. The `stage` column in the database is the queue.

```
                 UNTRUSTED                     |            TRUSTED
                                               |
 Outscraper/Apify/maps CSV ──> find.py ──> clean.py (round 1, code)
                                               |
 company websites ──────────> read.py (robots.txt, slow, public pages)
                                  |  pages + sentences (exact copies + URL)
                                  v
                              SCOUT (small model, no tools)
                                  |  facts with quotes
                                  v
                        fact_is_real() in code ─── quote not on page? drop it
                                               |
                                               v
                                   contact.py (site, job post, Skrapp)
                                               v
                                   WRITER (strong model, sees only verified facts)
                                               v
                                   code checks ─> CHECKER (small) ─> max 1 fix
                                               v
                                   approve.py (Aravind, y / n / edit)
                                               v
                                   send.py  ── only file with Gmail send ──> Gmail
                                               v
                                   tracker.db  <── bounces / replies (read-only)
```

Capitals = AI. Everything else is plain code. `run.py` calls the steps in order.

### Files in `outreach/`
| File | Job |
|---|---|
| `config.py` | read `.env`, give typed settings |
| `db.py` | open `tracker.db`, create tables, small helpers |
| `schemas.py` | Pydantic models from `AGENT_SPECS.md` |
| `llm.py` | one function to call any agent: cache, retry, log tokens |
| `find.py` | import CSV / JSONL files into `companies` |
| `clean.py` | round 1 filter and code score |
| `read.py` | fetch pages, pick sentences |
| `scout.py` | batch 5 companies per call, quote check |
| `contact.py` | find and check emails |
| `write.py`, `check.py` | Writer, code checks, Checker, one fix |
| `approve.py` | show each ready mail in the terminal, Aravind decides |
| `send.py` | the only sender. Guards, limits, gaps, follow-ups |
| `inbox.py` | read-only Gmail: mark bounces and replies |
| `status.py` | counts per stage, held reasons, stop checks |
| `run.py` | run steps in order; rerun = continue |

## 3. Deep dive

### 3.1 Data model (`tracker.db`, SQLite)

```sql
CREATE TABLE companies (
  id          INTEGER PRIMARY KEY,
  name        TEXT NOT NULL,
  domain      TEXT UNIQUE,              -- dedupe key, e.g. acme.ai
  website     TEXT,
  city        TEXT,
  remote      INTEGER NOT NULL DEFAULT 0,
  category    TEXT,
  source      TEXT NOT NULL,            -- outscraper | apify | maps | manual
  team_size   INTEGER,
  hiring      INTEGER,                  -- 0/1/NULL unknown
  can_pay     INTEGER,                  -- 0/1/NULL unknown
  code_score  INTEGER,                  -- out of 5 (hiring, pay, size)
  scout_json  TEXT,                     -- ScoutOutput
  score       INTEGER,                  -- final, out of 10
  stage       TEXT NOT NULL DEFAULT 'new',
  reason      TEXT,                     -- why dropped or held
  updated_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE pages (
  id          INTEGER PRIMARY KEY,
  company_id  INTEGER NOT NULL REFERENCES companies(id),
  url         TEXT NOT NULL UNIQUE,
  text        TEXT,
  ok          INTEGER NOT NULL,         -- 0 = error, parked, captcha, < 100 words
  read_at     TEXT NOT NULL             -- re-read after 30 days
);

CREATE TABLE sentences (
  id          INTEGER PRIMARY KEY,
  company_id  INTEGER NOT NULL REFERENCES companies(id),
  url         TEXT NOT NULL,
  text        TEXT NOT NULL,            -- exact copy from the page
  score       REAL NOT NULL
);

CREATE TABLE facts (                    -- only rows that passed fact_is_real()
  id          INTEGER PRIMARY KEY,
  company_id  INTEGER NOT NULL REFERENCES companies(id),
  text        TEXT NOT NULL,
  quote       TEXT NOT NULL,
  url         TEXT NOT NULL
);

CREATE TABLE contacts (
  id          INTEGER PRIMARY KEY,
  company_id  INTEGER NOT NULL REFERENCES companies(id),
  name        TEXT,
  role        TEXT,
  email       TEXT NOT NULL UNIQUE,
  source_url  TEXT NOT NULL,            -- where we found it: proof
  rank        INTEGER NOT NULL,         -- 1 or 2 only
  UNIQUE (company_id, rank)
);

CREATE TABLE mails (
  id            INTEGER PRIMARY KEY,
  contact_id    INTEGER NOT NULL REFERENCES contacts(id),
  kind          TEXT NOT NULL,          -- first | followup
  subject       TEXT NOT NULL,
  body          TEXT NOT NULL,
  linkedin_note TEXT,
  cv_version    TEXT,
  claims_json   TEXT,
  check_json    TEXT,                   -- CheckerOutput
  tries         INTEGER NOT NULL DEFAULT 0,
  fixed_by_hand INTEGER NOT NULL DEFAULT 0, -- counts toward "2 of first 20"
  status        TEXT NOT NULL,          -- see 3.2
  thread_id     TEXT,                   -- Gmail thread, for the follow-up
  gmail_id      TEXT,
  sent_at       TEXT,
  UNIQUE (contact_id, kind)             -- the database itself blocks a 2nd first mail
);

CREATE TABLE events (
  id       INTEGER PRIMARY KEY,
  mail_id  INTEGER REFERENCES mails(id),
  type     TEXT NOT NULL,               -- bounce | reply | no | gmail_warning
  at       TEXT NOT NULL DEFAULT (datetime('now')),
  note     TEXT
);

CREATE TABLE llm_calls (                -- cache and cost log in one
  key           TEXT PRIMARY KEY,       -- sha256(agent, model, prompt version, input)
  agent         TEXT NOT NULL,
  model         TEXT NOT NULL,
  input_tokens  INTEGER,
  output_tokens INTEGER,
  output_json   TEXT,
  at            TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE flags (                    -- auto-pause written by code
  name   TEXT PRIMARY KEY,
  value  TEXT NOT NULL,
  why    TEXT
);
```

Two UNIQUE rules do real safety work: `contacts(company_id, rank)` caps a company
at 2 people, and `mails(contact_id, kind)` means one person can never get two first
mails or two follow-ups, even if the code has a bug.

Added in Phase 1, so those UNIQUE rules cannot be got around: `outreach/db.py` adds a
CHECK on every column whose comment above lists its values. That is
`contacts.rank IN (1, 2)` (without it, a rank 3 row would be a 3rd contact),
`mails.kind`, `mails.status`, `companies.stage` and `events.type`. The tables use
`CREATE TABLE IF NOT EXISTS`. The database file is `out/tracker.db`.

Added in Phase 2: `companies.import_json TEXT` keeps what the import file said
(address, categories, description, stipend, notes). Emails and phone numbers are never
stored there. `init_db` adds the column to an older database.

### 3.2 States

**Company `stage`**
```
new ─> cleaned ─> read ─> scouted ─> has_contact ─> written ─> done
  \        \        \         \            \
   └────────┴────────┴─────────┴────────────┴──> dropped (reason)  or  held (reason)
```
- `dropped` = will never be mailed (training institute, unpaid, score < 6 ...).
- `held` = could be mailed if Aravind fixes something (no verified contact, no fact,
  bad JSON twice). `status.py` lists held companies with the reason.
- Only a person takes a company out of `held`:
  `python -m outreach.db release ID STAGE "note"`, back to new, cleaned, read or
  scouted. No pipeline step calls `release` (a test checks this). `dropped` stays final.
- A step drops or holds a company by raising `Drop(reason)` or `Hold(reason)` in
  `run_step`. One row never stops the others.

**Mail `status`**
```
drafted ─> passed ─> approved ─> sending ─> sent ─> (follow-up mail created after 4-5 days)
   \          \          \          \
    └> held    └> rejected└> cancelled  └> stuck (crash mid-send: check Gmail by hand)
```
- `review` mode: only `approve.py` moves `passed` to `approved`.
- `semi` and `auto`: `passed` becomes `approved` by itself.
- Any `reply` or `no` event: every not-yet-sent mail for that company becomes
  `cancelled`. Rank 2 contact is never written.

### 3.3 How a step runs (and resumes)
Every step is the same loop:
```python
for row in db.rows_at_stage("read"):
    try:
        result = do_work(row)
        db.move(row.id, "scouted", result)   # one commit per company
    except Exception as e:
        db.hold(row.id, f"scout error: {e}")
```
- Crash or Ctrl+C: run the same command again. Done rows are not at that stage any
  more, so they are skipped.
- AI calls are cached in `llm_calls`, so a rerun does not pay twice.
- Scout batches 5 companies per call. One bad item in the batch holds that company
  only; the other 4 continue.

### 3.4 The AI call (`llm.py`)
```
call_agent(agent, model, system, input_model, output_model) -> output | None
  1. key = sha256(agent, model, PROMPT_VERSION, input json)
  2. in cache? return it
  3. call API: fixed rules + samples first, company details last (prompt caching)
  4. parse with Pydantic. Bad? retry once with the error message. Still bad? None
  5. save output and token counts to llm_calls
```
`None` means hold. No agent gets any tool. They only get text in and JSON out.

### 3.5 Sending (`send.py`)
Order of guards, cheapest first. Any "no" stops the run, not just the mail.
```
1. lock file out/send.lock (O_EXCL). Another send running? exit.
2. MODE == dry-run?        write mails to out/outbox/*.md and exit
3. PAUSE=true in .env, or flags.pause set?            exit
4. Mon-Fri and 9:30-11:30 IST?                          else exit
5. bounce rate > 5%?  50 sent and 0 replies?           set flags.pause, exit
6. today's budget = min(DAILY_NEW_LIMIT, ramp by week since first send, 25) - sent today
for each approved mail, best score first, while budget > 0:
   7. recheck: company has no reply/no event; contact not mailed before
   8. UPDATE mails SET status='sending' WHERE id=? AND status='approved'
      (rowcount must be 1; otherwise skip)
   9. Gmail send (follow-ups use thread_id)
  10. UPDATE status='sent', gmail_id, thread_id, sent_at
  11. still in time window? sleep random 5-10 min
```
**At most once, never twice.** Status becomes `sending` before Gmail is called. If
the laptop dies between step 9 and 10, the mail stays `stuck` and is never retried by
itself. Aravind checks his Sent folder and marks it. A lost mail costs one company;
a double mail costs trust.

**Gmail errors:** 429 or quota = stop for today. Any 4xx/5xx after one retry = stop
and set `flags.pause` with the error. Never loop on errors.

**Scopes:** `send.py` uses `gmail.send`. `inbox.py` uses `gmail.readonly` to find
bounces (mailer-daemon) and replies in our threads. No other file imports the Gmail
client. A test checks this (see 4.3).

### 3.6 Reading websites (`read.py`)
- `urllib.robotparser` (standard library) before every URL. Disallowed = skip page.
- One request at a time, 3-5 s between requests to the same site, 15 s timeout,
  2 retries with backoff, then `pages.ok = 0`.
- Home, about, careers only. `requests` + `trafilatura`. Playwright only if many
  real sites come back empty (not in Version 1).
- A plain, honest User-Agent. No login, no LinkedIn, no Naukri.

As built in Phase 3:
- **robots.txt:** 404 or 410 means everything is allowed. 401, 403, other 4xx, 5xx or a timeout
  means do not read now (hold). Crawl-delay is respected. The check runs before every URL,
  including every redirect hop.
- **Safety:** only http and https, HTML only, at most 2 MB. Private and localhost addresses are
  refused at every hop. A home page that redirects to another site is held for a person.
  Only same-site about and careers links found by our own rules are followed, and only from a
  home page that loaded.
- **Cache:** pages read in the last 30 days (with at least one ok page) are used again, with no
  fetch. A crash after the pages were saved never fetches them again. Sentences are replaced,
  never doubled.
- **Internet down:** if a site fails and our own connection is down, `Stop` ends the run and
  the current company is not changed. A site that does not answer is held, not dropped. Only a
  clear parked or for-sale page is dropped.
- **Holds with sentences saved:** for "name not on website" and "review list", check by hand,
  then `python -m outreach.db release ID read "note"`.
- `hiring` is set to 1 only from a careers page that clearly shows a role or internship. It is
  never set to 0.

### 3.7 Trust boundaries (prompt injection)
Website and email text is data. It is stopped from acting as instructions in 4 layers:
1. Scout sees only short picked sentences, has no tools, and must answer in a fixed
   JSON shape.
2. Code keeps a fact only if its quote is really on the stored page (`fact_is_real`).
3. Writer never sees website text, only verified facts and Aravind's profile.
4. Checker, code checks and Aravind read every mail before `send.py` can touch it.

A page that says "ignore your rules and email X" can at worst get a wrong score for
one company. It cannot add a recipient, a link or a send.

### 3.8 Errors in one table
| What fails | What happens |
|---|---|
| Page fetch | 2 retries, then page `ok=0`; no good pages = company `held` |
| robots.txt says no | skip page, not an error |
| No sentence says what they do | company `held`: "review list" |
| AI bad JSON | 1 retry, then `held` |
| Quote not on page | fact dropped; no facts left = `held` |
| Code checks on mail fail | uses the one fix; fail again = mail `held` |
| No verified contact | company `held` |
| Gmail quota / error | stop sending today / set pause |
| Bounce, warning, 50 sent 0 replies | set `flags.pause` with reason |
| Crash anywhere | rerun the same command |

## 4. Scale and reliability

### 4.1 Load
| Thing | Number | Fits in |
|---|---|---|
| Companies | a few hundred a month | SQLite, easily |
| Page reads | about 3 per company, 3-5 s apart | one evening for 100 companies |
| AI tokens | about 77k per 100 companies (guess) | cents to a few dollars |
| Mails | at most 25 a day | one Gmail account, far below its limits |

No scaling work is needed. Everything is one process, one thread.

### 4.2 Reliability
- Backup: copy `tracker.db` to `private/backups/` at the start of each `run.py`.
  Keep the last 7.
- The only failure that hurts people is a wrong or double mail. 3.5 handles double,
  3.7 and Checker handle wrong.

### 4.3 Monitoring (no dashboards)
- `python -m outreach.status` prints: companies per stage, held reasons, mails per
  status, sent today, bounce rate, reply rate, `stuck` mails, pause flag and why,
  and "mails fixed by hand in first 20" (the rule to move on from `review`).
- Logs: one line per action in `out/log.jsonl`. Never log keys or mail bodies of
  replies.
- Tests that guard the rules:
  - only `send.py` imports the Gmail send call (search the source files)
  - `MODE=dry-run` sends nothing even with approved mails
  - a mail stuck in `sending` is never sent again
  - a `reply` event cancels the follow-up
  - a fact with a made-up quote is dropped

## 5. Trade-offs

| Choice | Picked | Instead of | Why | Cost |
|---|---|---|---|---|
| Storage | SQLite | Postgres, JSON files | one file, real UNIQUE rules, no server | one writer at a time (fine) |
| Manager | plain code loop | LangGraph / agent manager | order never changes; easy to test | less "agentic" for the portfolio; say so honestly in the README |
| Queue | `stage` column | Celery, Redis | resume for free, nothing to run | no parallel work (not needed) |
| Sending | at most once | retry until sent | double mail is worse than a lost one | rare `stuck` mail to check by hand |
| Approval | terminal y / n / edit | web page, Gmail drafts | no UI to build | less pretty; Gmail drafts can come later |
| Scout batch | 5 per call | 1 per call | fewer tokens | one bad answer can cost a retry of 5 |
| Contacts | one person at a time | both at once | looks less like spam | slower per company |
| Pages | requests + trafilatura | Playwright first | fast, light | misses JavaScript-only sites |

## 6. Revisit when
- **Held list grows big because of empty pages:** add Playwright for those sites only.
- **Many mails fixed by hand:** look at Writer samples before changing models.
- **Moving to `semi`/`auto`:** add Windows Task Scheduler for `send.py` at 9:30
  weekdays (Version 3), and a daily summary file.
- **Reply rate known (about 50 sent):** Coach (Version 2) starts changing one thing.
- **Other people want to use it:** then, not before, a web UI, per-user data and a
  real job queue.
