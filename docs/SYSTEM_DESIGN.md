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
no cloud server. The `stage` column in the database is the queue. The only web
server is the local dashboard (3.9), on 127.0.0.1, which calls the same functions
as the commands.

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
| `strategy.py` | load and check `private/strategy.yaml` (3.11): fields, support, no safety keys |
| `scout.py` | batch 5 companies per call, quote check, score rules (3.12) |
| `refresh.py` | score again after the resume or strategy changed (3.12) |
| `contact.py` | find and check emails on the company's own pages; `add` and `list` commands (3.13) |
| `write.py`, `check.py` | Writer, code checks, Checker, one fix |
| `approve.py` | show each ready mail in the terminal, Aravind decides |
| `send.py` | the only sender. Guards, limits, gaps, follow-ups |
| `inbox.py` | read-only Gmail: mark bounces and replies |
| `status.py` | counts per stage, held reasons, stop checks |
| `run.py` | run steps in order; rerun = continue. `run_today()` is shared with the dashboard |
| `dashboard/` | local web dashboard (3.9): FastAPI app, Jinja templates, `static/htmx.min.js`, `static/style.css` |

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
  approved_hash TEXT,                   -- sha256 of the approved subject, body and address
  approved_at   TEXT,
  UNIQUE (contact_id, kind)             -- the database itself blocks a 2nd first mail
);

CREATE TABLE events (
  id       INTEGER PRIMARY KEY,
  mail_id  INTEGER REFERENCES mails(id),
  company_id INTEGER REFERENCES companies(id), -- a mark can come before any mail is sent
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

Added in Phase 5 (also added by `init_db` to an older database): `companies.contact_json`
(what contact.py checked: pages with their status, emails found and why each was used or
not, hidden-email pages, MX result; never page snippets or phone numbers);
`contacts.found_by` (`site`, `skrapp` or `hand`) and `contacts.mx` (the MX host that
passed); table `skrapp_lookups` (every paid lookup, unique per name and domain).

Added in Phase 6 (also added by `init_db` to an older database): `mails.profile_version`
(the version the mail was written with; refresh replaces unsent mails from an older one),
`mails.not_ready` (why it may not be sent yet, e.g. "not ready to send: resume link
missing") and `mails.tokens_json` (Writer and Checker tokens). Two triggers refuse any
INSERT or UPDATE that makes a mail with `not_ready` set `approved`, `sending` or `sent`, so
no later code can approve it by mistake.

Added in Phase 4 (also added by `init_db` to an older database):
- `companies.can_pay_why`: the company's own sentence that set `can_pay = 1`.
- `companies.decided_by`: `rule` (final) or `score` (Scout's decision, can be scored
  again by `refresh.py`). Set on every drop and hold.
- `companies.profile_version`: the allowed-profile + strategy version Scout scored with.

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
- A hold made by `contact.py` has `decided_by = 'contact'`: only a contact added by hand
  (`python -m outreach.contact add`) or a person's release moves it on. `refresh` ignores it.
- Only a person takes a company out of `held`:
  `python -m outreach.db release ID STAGE "note"`, back to new, cleaned, read or
  scouted. It deletes the company's `held` mails (no other mail), so the Writer writes a new one.
  No pipeline step calls `release` (a test checks this). `dropped` stays final.
- A step drops or holds a company by raising `Drop(reason)` or `Hold(reason)` in
  `run_step`. One row never stops the others.

**Mail `status`**
```
drafted ─> passed ─> approved ─> sending ─> sent ─> (follow-up mail created after 4-5 days)
   \          \          \          \
    └> held    └> rejected└> cancelled  └> stuck (crash mid-send: check Gmail by hand)
```
- `review` mode: only `approve.py` moves `passed` to `approved`.
- `semi` and `auto`: `passed` becomes `approved` by itself, except a mail with
  `warnings` (a RED or yellow doubt left after the fix), which always waits for Aravind.
- An edit, from the terminal or the dashboard, sends a `passed` or `approved` mail
  back to `drafted`. Code checks and Checker run again: pass = `passed` (needs a new
  approval), fail = `held`. The mail is counted as fixed by hand.
- Any `reply` or `no` event: every not-yet-sent mail for that company becomes
  `cancelled`. Rank 2 contact is never written.
- Phase 6 (`write.py`) saves a new mail as `passed` (company -> `written`) or `held`
  (company -> `held`, `decided_by = 'write'`) in one go; `drafted` is the status an edited
  mail gets (Phase 7). A crash before the save costs nothing on rerun: the AI answers are
  cached.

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
- From Phase 4 on, each step's main work is a function that takes a connection and
  returns results (counts, rows, reasons). Only `main()` prints or asks for input.
  The commands and the dashboard (3.9) call the same functions.

### 3.4 The AI call (`llm.py`)
```
call_agent(agent, model, system, input_model, output_model) -> output | None
  1. key = sha256(agent, model, PROMPT_VERSION, PROFILE_VERSION, input json)
     PROFILE_VERSION = sha256(allowed profile + strategy.yaml): a new resume or
     strategy never reuses an old answer
  2. in cache? return it
  3. call API: fixed rules + samples first, company details last (prompt caching)
  4. parse with Pydantic. Bad? retry once with the error message. Still bad? None
  5. save output and token counts to llm_calls
```
`None` means hold. No agent gets any tool. They only get text in and JSON out.

**Providers (added in Phase 4):** `LLM_PROVIDER` is `anthropic` or `groq` (default
`anthropic`). Each sits behind one small interface, `Provider.complete(...) -> Reply`, so
Scout, refresh and strategy do not know which is used. Every rule below applies to both.
- **Groq** (`GroqProvider`, OpenAI-compatible chat API, `GROQ_API_KEY` in `.env`): default
  model `openai/gpt-oss-120b` for every agent (`SCOUT_MODEL` / `STRATEGY_MODEL` change it),
  `response_format` = strict `json_schema` (`llm.strict_schema`: every property required,
  optional ones nullable, `additionalProperties: false`, only supported keywords; Pydantic
  still checks the limits), `reasoning_effort: low`, `max_completion_tokens` = answer size
  + 1,500 tokens of room for reasoning, no tools.
- **Free-plan limits** are settings: `GROQ_RPM` 10, `GROQ_RPD` 100, `GROQ_TPM` 8000,
  `GROQ_TPD` 200000. Every call is stored in table `llm_usage` of ONE shared file
  (`USAGE_DB_PATH`, default `out/llm_usage.db`) used by every database, so a restart, a test
  copy and a real run all count against the same daily limit. `llm.import_usage` copies
  earlier rows from other databases into it.
  Before a call the `Limiter` waits (printing "waiting N seconds") to stay under the
  minute limits. At the daily limit it raises `DailyLimit` (an `AccountStop`): the run
  stops, companies stay unchanged, continue tomorrow (rolling 24 hours). A call that is
  bigger than the whole minute limit stops with a hint to use `--batch 1`.
- **A 429** for the minute limit: wait `retry-after` seconds, retry, at most 3 times. A 429
  that names a daily limit stops at once.
- The cache key uses `provider:model`, so another provider never reuses an answer.
- Anthropic: a 400 saying the credit balance is too low shows "no credit: add some in the
  Console".

As built in Phase 4 (`outreach/llm.py`, Anthropic Python SDK 2.x):
- `call_agent(client, model, system, context, untrusted, output_model, budget, ...)`
  sends `messages.create` with **no `tools`**, structured output
  (`output_config.format` = JSON schema of the Pydantic model, minus the keywords the
  API does not accept; Pydantic checks the full model in code) and `effort: low`.
- Order: `system` (fixed rules + 2 invented examples, cached) -> `<context>` (allowed
  profile and fields, cached) -> company text last, inside `<untrusted_company_text>`
  with a note that it is data, never instructions.
- Bad JSON, a failed code check or a refusal: the error goes back once, then `None`.
- 401, 402, 403, 429, 529, 5xx, other API errors and no network raise `AccountStop`
  (a `Stop`): the run ends and the companies not yet decided stay where they were. The
  message never contains the key. The SDK itself retries twice first.
- `Budget(MAX_TOKENS_PER_RUN)` (default 100,000): before every call, used + estimate
  (characters / 4 + max_tokens) must fit, or `TokenLimit` stops the run first. Real
  `usage` tokens (cache reads and writes included) are added after each call. LM Studio calls
  are free and do not count (a local Scout must not stop the paid Writer).
- Cache: one `llm_calls` row per company, key = sha256(agent, model, PROMPT_VERSION,
  profile_version, that company's input). A different batch never pays twice; the
  call's tokens are split evenly over its companies.
- Models from `.env`: `SCOUT_MODEL` (default `claude-haiku-5-5`), `STRATEGY_MODEL`
  (default `claude-sonnet-5-5`).

### 3.5 Sending (`send.py`)
Order of guards, cheapest first. Any "no" stops the run, not just the mail.
```
1. lock file out/send.lock (O_EXCL). Another send running? exit.
2. MODE == dry-run?        write mails to out/outbox/*.md and exit
3. PAUSE=true in .env, or flags.pause set?            exit
4. Mon-Fri and SEND_START-SEND_END local time (inside 9:00-18:00)?  else exit
5. bounce rate > 5%?  50 sent and 0 replies?           set flags.pause, exit
6. today's budget = min(DAILY_NEW_LIMIT, ramp by week since first send, 25) - sent today
for each approved mail, best score first, while budget > 0:
   7. recheck: PAUSE and flags.pause still off; company has no reply/no event;
      contact not mailed before
   8. UPDATE mails SET status='sending' WHERE id=? AND status='approved'
      (rowcount must be 1; otherwise skip)
   9. Gmail send (follow-ups use thread_id)
  10. UPDATE status='sent', gmail_id, thread_id, sent_at
  11. still in time window? sleep random 5-10 min (once per sent mail, not for skipped ones)
```
**At most once, never twice.** Status becomes `sending` before Gmail is called. If
the laptop dies between step 9 and 10, the mail stays `stuck` and is never retried by
itself. Aravind checks his Sent folder and marks it. A lost mail costs one company;
a double mail costs trust.

**Gmail errors:** 429 or quota = the mail goes back to `approved`, stop for today. Any other
error = the mail is `stuck`, set `flags.pause` with the error, stop. No retry: the mail may
have gone.

**Scopes:** `send.py` uses `gmail.send`. `inbox.py` uses `gmail.readonly` to find
bounces (mailer-daemon) and replies in our threads. No other file imports the Gmail
client. A test checks this (see 4.3).

As built in Phase 7:
- The lock holds its start time and is treated as old after 3 hours (no pid check).
- Before each mail the approved hash (subject, body, address) is checked again. `claim()` also
  matches subject, body and hash in the `UPDATE`.
- A mail found `sending` at the start of a run becomes `stuck`.
- Today's count is read from `mails.sent_at` (local time), so it survives a restart.
- dry-run changes nothing: it writes `out/outbox/<mail id>.md` with the guards that would have
  stopped the mail in real use.
- `python -m outreach.send --clear-pause` removes the pause flag written by code.
- Outside dry-run `main()` makes the Gmail client (`outreach/gmail.py`, Phase 9); without a saved login it stops.
- Approval (`approve.py`) saves `mails.approved_hash` and `approved_at`; a database trigger refuses
  `approved` or `sending` without the hash. Any text change takes the approval away.
- The resume link (`strategy --resume-link URL [--field ID]`) is not part of the profile version.
  Changing it updates unsent mails by code, with no AI call, and removes their approval.
- `mark.py` saves the event with `events.company_id` and cancels the company's unsent mails.
- `refresh` deletes unsent mails written with an old version, including approved ones; the new
  mail needs approval again.

As built after Phase 7 (safety gaps):
- One database: outside dry-run, `send.run` refuses any database file other than `out/tracker.db`.
- Sent log `private/sent_log.csv` (time, company, domain, sha256 of the lower-case email, mail id,
  result). A mail whose email or company domain is in it as `sending`, `sent` or `stuck` is skipped,
  even on a fresh database. Order: check log, `claim`, log `sending`, Gmail, log `sent` / `stuck` /
  `not-sent` (429). If the log line cannot be written the mail goes back to `approved` and the run
  stops; an unreadable log stops the run before any mail.
- `python -m outreach.mark was-sent|not-sent MAIL_ID` settles a `stuck` mail after you looked in
  Gmail (not-sent: back to `passed`, needs approval again).
- Mode gate (`approve.mode_problem`): `semi` needs 20 mails sent and at most 2 of the first 20 sent
  fixed by hand; `auto` also needs 50 sent. `send.run` and `auto_approve` both check it;
  `status` shows what is missing. The first 20 sent count as the review ones (no per-mail mode).

As built in Phase 9 (real Gmail):
- `outreach/gmail.py` is the real client: scope `gmail.send` only, plain text, no From header (Gmail
  uses the logged-in account), one HTTPS call. Only `send.py` imports it (test).
- First login opens the browser (`python -m outreach.send --test-to-self`); the token is saved in
  `private/gmail_token.json` and is never printed or logged. A normal run never opens a browser: with
  no usable login it stops and says so. Google expires the login after 7 days while the consent
  screen is in "Testing".
- `--test-to-self` sends one mail "InternPilot test" to `profile.yaml code_only.email` only, in any
  mode, ignoring the company list, daily limit and time window; it stops for `PAUSE=true`, and never
  opens the database or the sent log.

As built in Phase 10A (inbox and follow-ups):
- `inbox.py` reads Gmail with its own login (`gmail_read.py`, scope `gmail.readonly`, token
  `private/gmail_read_token.json`): GET calls only, message headers only (`format=metadata`), so no
  mail text is fetched or saved. It reads only the threads of mails we sent (`mails.thread_id`) and
  mailer-daemon / postmaster mail whose failed address is one we sent to. A message in our thread
  without the SENT or DRAFT label is a reply; one from mailer-daemon is a bounce. Each goes through
  `mark.mark` (same rules as a hand mark); `events` keeps the type, the message's date and
  `thread <id>`. Safe to run again: one reply and one bounce event per company at most.
- It also saves the first mail's `Message-ID` header (`mails.message_id`); Gmail needs it
  (In-Reply-To / References) to put a follow-up in the same thread.
- `python -m outreach.inbox` reads, then `followup.create_due` makes one follow-up (`kind='followup'`,
  status `passed`, same `thread_id`, subject `Re: ...`) for every first mail sent 4 or more working
  days ago (Mon-Fri, holidays not counted) with no reply, no and bounce. Fixed text, no AI, with a
  quote of the first mail below. UNIQUE (contact_id, kind) means never a second one, even if it was
  rejected.
- Follow-ups are approved and sent like any mail, but: they go after all new mails, they count in
  the daily limit and `sent_today`, the sent log only blocks a follow-up that is itself in the log,
  they need no resume-link line (the quote has it), and a newer profile does not make them old (fixed
  text, a quote of a mail that was already sent). `send.run` reads the inbox before the first
  approved follow-up (`inbox_check`); with no inbox check, or if it fails, no follow-up is sent.
  Bounce, reply and "50 sent, no reply" rates and the mode gate count first mails only.
- `status` shows replies, bounces, follow-ups due / waiting / sent and "REPLY TODAY" for every reply
  until you run `python -m outreach.mark answered COMPANY_ID`.

As built in Phase 11:
- Setup gate: outside dry-run, `send.run` refuses while `setup_check.missing` names a step, and also
  when it is not given the check. `--test-to-self` is not covered: it only mails your own address.
- `--scheduled` (the Auto-send task): all guards, plus `AUTO_SEND` is read again before each mail, so
  switching it off stops a run between two mails. Every run writes its end to `out/last_send.json`.
- `autosend.py` makes the Windows task "InternPilot send" (Mon-Fri 9:40 local time, or 10 minutes after the
  window opens if 9:40 is outside it; also on battery; one at a time; 4-hour limit).
- Links: at most 3, each one exactly a link code adds (`write.code_links`: resume, LinkedIn, GitHub);
  checked again in `approve()`. `approve.resign` changes the signature of unsent mails by code and
  removes their approval; a signature changed by hand is left alone.

### 3.6 Reading websites (`read.py`)
- `urllib.robotparser` (standard library) before every URL. Disallowed = skip page.
- One request at a time, 3-5 s between requests to the same site, 15 s timeout,
  2 retries with backoff, then `pages.ok = 0`.
- Home, about, careers only. `requests` + `trafilatura`. A page that is empty until its
  JavaScript runs is opened once in the installed Edge or Chrome (below). No Playwright.
- A plain, honest User-Agent. No login, no LinkedIn, no Naukri.

As built in Phase 3:
- **robots.txt:** 404 or 410 means everything is allowed. 401, 403, other 4xx, 5xx or a timeout
  means do not read now (hold). Crawl-delay is respected. The check runs before every URL,
  including every redirect hop.
- **Safety:** only http and https, HTML only, at most 5 MB. Private and localhost addresses are
  refused at every hop. A home page that redirects to another site is held for a person, except
  the same name with another ending (acme.in -> acme.ai): the new domain is read and saved.
- **JavaScript pages (24 Dec 2026):** a normal answer (200) with scripts and under 100 words is
  opened once with `--headless --dump-dom` in the Edge or Chrome of this computer: an empty
  throw-away profile, no images, our own User-Agent, 45 s at most. The browser can reach only
  that host at the address already checked; other sites, localhost and the home network are
  blocked. robots.txt is checked for the page, not for each script file the page loads.
  The first look is too short (0.2 s of page time) to pass a "checking your browser" page: if
  the site shows one, it stays held. Captcha and error pages are never opened this way, nor pages that hide their email address.
  No browser = held, as before.
- **Read again:** the Companies page has one button for sites that could not be read.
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

Changed before Phase 4 (3.11): sentence keywords are the general words in code (hiring,
intern, funding, customers ...) plus every field's `website_keywords` from
`private/strategy.yaml`. No field words (AI, vision, ML ...) are fixed in code.
`python -m outreach.read --repick` picks sentences again from saved pages of any age,
with no website visits and no stage change.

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

### 3.9 Dashboard (`outreach/dashboard/`, Phase 7B)
A local web page for the work the commands already do. It adds screens, not rules.

**Stack**
- FastAPI, Jinja templates and HTMX. No React, no Node and no build step.
- `htmx.min.js` is a saved file in `static/`, with no CDN, so it works offline. There
  is one plain CSS file.
- New packages: `fastapi`, `uvicorn`, `jinja2`, `python-multipart`; for the resume
  upload (3.10) also `pypdf` and `ruamel.yaml`.
- Start: `python -m outreach.dashboard` serves http://127.0.0.1:8765. The host is fixed
  in code, not read from settings, so it can never listen on the network by mistake.

**Screens.** Every screen's header shows the mode, the pause state and a PAUSE button.

| Screen | Shows | Can do |
|---|---|---|
| Home | companies per stage, held reasons, mails ready, sent today / limit, `stuck` mails, keys set / missing, "Run today" progress, the resume link used in mails | Run today, Stop, upload resume and review the changes (3.10), choose the resume link |
| Review mails | one `passed` mail at a time: text, each fact with its quote and URL, the contact and its source, the score | A approve, E edit, R reject (R8) |
| Companies | list by stage with search; held reason; pages and sentences | release a held company with a note (`db.release`) |
| My profile | `profile.yaml`, read-only; TODO fields highlighted; `target_not_achieved` marked "not achieved, never used in mails" | nothing: edit the file in the editor |
| Results | the `status.py` numbers: bounce rate, reply rate, fixed by hand in first 20, tokens | nothing |

**One set of rules**
- Every button calls the same function as the command: approve / edit / reject from
  `approve.py`, `db.release`, the `status.py` summary and `run.run_today()`.
- The dashboard has no checks, limits or filters of its own.
- Dashboard files write nothing to the database themselves. A test searches
  `outreach/dashboard/` for `INSERT`, `UPDATE` and `DELETE`, and finds none.

**Approve, never send**
- The dashboard can move a mail to `approved`. It never imports `send.py` or the
  Gmail client: the import test in 4.3 covers `outreach/dashboard/` too.
- Sending is `python -m outreach.send` in the terminal or the Auto-send task, with every guard in 3.5.
- "Run today" ends at mails ready for review. It does not send.

**Edit.** Saving an edited mail removes its approval. The mail goes back to `drafted`,
and code checks and Checker run again (3.2). It needs a new A before it can be sent.

**Run today**
- It is one background thread in the dashboard process, running `run.run_today()`:
  clean, read, scout, contact, write and check, on whatever is waiting. Importing new
  company files stays a terminal command.
- **Lock.** `out/run.lock` is made with `O_EXCL` and holds the process id and start
  time. `run.py` in the terminal takes the same lock, so two runs never overlap,
  whichever side starts them. A lock whose process is gone is free: the next run takes it
  (`db.lock_held`).
- **Stop.** This sets a stop flag. The job finishes the company it is on (one commit
  per company, 3.3), then exits.
- **Continue.** Press "Run today" again. The stage queue picks up where it stopped,
  with no duplicates.
- **Progress.** Home asks for the job status every 2 s: step, done, held, last error.

**PAUSE**
- The button sets `flags.pause` ("paused from dashboard") at once.
- The run job checks pause before each company, and `send.py` checks it before each
  mail (3.5 step 7).
- Work already started finishes. A mail in `sending` is never cut off halfway.
- Unpausing asks "are you sure?" and shows why it was paused. `PAUSE=true` in `.env`
  cannot be cleared from the dashboard.

**Settings (changed in Phase 11)**
- Each key shows only "set" or "missing". The key value never reaches a template, log or error.
- `settings_edit.py` holds all saving: run lock, new files checked together by the real loaders,
  backup set in `private/settings.backups/`, replace, Undo. One broken rule = nothing is saved.
- The mode button allows only dry-run and review, only after setup, only with the typed word. Undo
  never switches from dry-run back to a sending mode.
- Safety rules are shown and never editable; a request that sends one is refused.
- "Start my day" (`day.py`) replaces "Run today": inbox, follow-ups, signature, saved searches, then
  `run.run_all`. "Find companies" (`finder.py`) runs `tools/gmaps.exe` once a day and stops at a block.
- Setup (`setup_wizard.py`, `setup_check.py`): what is missing is worked out from the files each time.
  The Gmail logins run as separate programs (`outreach.send --login`, `outreach.inbox --login`).

**Security**
- **Host check.** A request whose `Host` is not `127.0.0.1:8765` or `localhost:8765`
  gets 400. This stops DNS-rebinding pages.
- **Other websites.**
  - GET never changes anything. Every change is a POST.
  - A POST must carry `HX-Request: true`, and `Sec-Fetch-Site: same-origin` or an
    `Origin` equal to our own. Anything else gets 403.
  - A form on another website cannot set these headers.
  - No CORS headers are ever sent.
- **Escaping.**
  - Jinja autoescape is on in every template, and `|safe` is never used on stored text.
  - Headers on every page: `Content-Security-Policy: default-src 'self';
    frame-ancestors 'none'` and `X-Content-Type-Options: nosniff`.
  - No inline scripts and no `hx-on`, so the CSP needs no `unsafe-inline`.
  - Links to company pages are shown as text with `rel="noopener noreferrer"`.
  - Website text stays data, never instructions (3.7).

**Design**
- Plain, one main column, system font, no images. It fits a 1366x768 laptop screen.
- Review keys: A approve, E edit, R reject. They work only when the cursor is not in a
  text box, and every key also has a button with the key letter on it.

**Tests** (FastAPI TestClient, temporary database, fake step functions)
- A wrong `Host` gets 400. A POST with no `HX-Request`, or from another site, gets 403.
- Approve sets `approved` and sends nothing. No dashboard file imports send or Gmail.
- Editing an approved mail makes it not approved, and the checks run again.
- A second "Run today" while one runs is refused. Stop, then continue, gives no
  duplicates.
- PAUSE stops the job before the next company.
- No page contains a key value; the mode changes only to dry-run or review, after setup, with the typed word.
- The sentence `<script>alert(1)</script>` is shown escaped.

### 3.10 Resume upload (Home screen, Phase 7B)
Keeps `profile.yaml` in step with a new resume. The AI only suggests changes;
code checks every suggestion, and Aravind approves each one. The work lives in
`outreach/resume.py` as functions (3.3), and the dashboard only calls them.

**1. Upload**
- One file, at most 5 MB. A request over 5 MB is refused before it is all read.
- It must start with `%PDF-` and open in `pypdf`. Anything else is refused.
- It is saved as `private/resumes/resume-YYYY-MM-DD.pdf`, or `-2`, `-3` on the same
  day. It is opened with mode `xb`, so an old file is never overwritten. The name
  comes from code, never from the uploaded file name.

**2. Text**
- `pypdf` reads the text. If there is no selectable text (under 200 characters,
  e.g. a scanned image), the page says "This PDF has no selectable text. Export it
  as a text PDF and upload again." and stops. There is no OCR.
- The text is untrusted data, like website text (3.7). It cannot give orders.

**3. Private details stay in code**
- Code reads the email and phone itself (regex) and offers them as `code_only`
  changes in step 6. The AI never sees them.
- Before any text goes to the AI, code removes: emails, phone numbers (+91,
  spaces and dashes too) and address lines (a line with a 6-digit PIN code, or
  with street words such as road, street, nagar, colony).
  `# ponytail: address check is a word list; add words if one gets through.`
- The AI never receives `code_only` or `target_not_achieved` from the profile
  either.
- A test checks that the text sent to the (fake) AI has no email, phone or PIN.

**4. AI suggests**
- It uses one `llm.py` call, agent `resume`, with no tools and JSON out.
- In: the cleaned resume lines and the current profile (without the fields above).
- Out: a list of `{field, action: add | change, value, proof}`. `proof` is the exact
  resume line.

**5. Code checks each suggestion. Any failure drops it.**
- `proof` must be an exact line of the cleaned resume text.
- Every number in `value` must also be in `proof`.
- `field` must be on an allowed list: projects, experience, skills, education, awards, links
  and research. The AI can never suggest `code_only`, `target_not_achieved`,
  `do_not_contact` or `resume_link`.
- **Targets.** If `proof` describes a target or goal (target, targeting,
  targeted, goal, aim, expected), code puts the numbers in that project's
  `target_not_achieved`, never in `result`. Code writes that field; the AI does not.

**6. Review screen** (one page, one Save button)
- The page shows the profile changes and, below them, the new strategy made from the
  changed profile (3.11): fields, keywords, roles, angles, each with its support.
- New items each have a tick box, unticked by default.
- Changed items show old, new and the proof line, each with a tick box, unticked
  by default.
- Missing items are profile items not found in the new resume. For each, Aravind
  picks Keep or Remove; Keep is the default.

**7. Save only what Aravind approves**
- Copy the current file to `private/profile.backups/profile-YYYYMMDD-HHMMSS.yaml`
  first.
- Write with `ruamel.yaml` (round-trip), so comments and order stay. Write a temp
  file, check that it loads, then `os.replace` it over the old one.
- **Undo** puts back the copy made by the last save. It is one level.
- Unsent mails (`drafted`, `passed` or `approved`) whose claims use a removed or
  changed item lose their approval and count as written with an old profile. They stay in
  Review mails with "Write this mail again" and cannot be approved before that. This is code
  only, with no AI. A removed fact can never be sent. A changed link only changes the signature.
  Undo makes these mails approvable again.

**8. Refresh, only on Yes**
- After saving, the page shows how many companies need new scores (stage
  `scouted` or `has_contact`) and how many unsent mails need a new check.
- It also shows the estimated tokens: the average per company from `llm_calls`,
  or the 3.4 guess marked "guess" while there is no data yet.
- Refresh runs only if Aravind presses Yes. It uses the same background job and
  `out/run.lock` as "Run today". Steps, in this order:
  1. strategy: write and check the new `strategy.yaml` (3.11)
  2. sentences: `read.repick` from saved pages, no website visits
  3. scores: Scout again for `scouted` and `has_contact` companies
  4. unsent mails: code checks and Checker again on `drafted`, `passed`, `approved`
- **The old version keeps working if a step fails.** Before step 1, code copies
  `profile.yaml`, `strategy.yaml` and `tracker.db` and sets `flags.pause`
  ("refresh running"), so nothing is sent from a half-updated state. Any failed step
  puts all 3 copies back and shows the error. The pause is cleared only after all 4
  steps succeed. A pause that Aravind or a guard set, before or during it, always stays.
- While a refresh runs the dashboard refuses approve, reject, edit, release, marks and resume
  saves, because a failed refresh would undo them. PAUSE always works.

**Resume link used in mails**
- `profile.yaml` has `resume_link` (the one mails use) and `resume_links` (every
  link entered, with a label and date). Only https links are accepted.
- Home shows the link in use and a list to pick another. Picking one and pressing
  Save is the only way it changes.
- A new upload never changes `resume_link`. If the newest upload is newer than the
  chosen link's date, Home says: "Your mails still link to <label>."

**Tests** (fake AI, temporary folders, sample PDFs made in the test)
- A non-PDF, a PDF over 5 MB and a PDF with no text are each refused, and nothing
  goes to the AI.
- Two uploads on the same day give two files, and the first is unchanged.
- The text sent to the AI has no email, phone or PIN line.
- A suggestion whose proof is not in the resume, or that has a number not in its
  proof, is dropped.
- A "targeting 30%" proof lands in `target_not_achieved`, not in `result`.
- Only ticked items are saved, Keep is the default for missing items, the backup
  exists, and Undo restores it exactly.
- The comments in `profile.yaml` survive a save.
- Removing a profile item un-approves an unsent mail that used it.
- Refresh does not start without Yes.
- An upload never changes `resume_link`.

### 3.11 Strategy (`private/strategy.yaml`, `outreach/strategy.py`)
Everything that depends on Aravind's skills comes from this file, not from code.

**The file.** 1-4 fields (4 since Phase 4). Each has: `id`, `name`, `company_types`, `search_words`,
`website_keywords`, `strong_match`, `contact_roles`, `best_projects`,
`supported_by` (skills, projects, optional experience), `mail_angle`, `demo_offer`,
`resume_link`. It is made from `allowed_profile(profile)`: no `code_only`, no
`target_not_achieved`. Written by hand now; Phase 4 adds the AI step that writes it.

**Checks in code** (`load_strategy` / `parse_strategy`; any failure = refused, the old
file stays):
- Pydantic with `extra="forbid"`; 1 to 4 fields; unique ids.
- `best_projects` may also name an experience company (e.g. EQOVE). Every time an
  experience entry goes to an AI, its `status` goes with it ("not live").
- `allowed_profile` is an **allow-list** (Phase 4): only `skills`, `target_roles`,
  `education.degree` / `education.status`, `experience` (company, role, facts, status,
  tools) and `projects` (name, details, tools, status, result, link). Everything else,
  including fields added later, is blocked; TODO values are left out.
- `python -m outreach.strategy --suggest`: the strategy model gets `allowed_profile`
  only, its answer must pass these same checks (one retry with the error), resume links
  are copied from the current file by code, and the diff is shown. It is saved, with a
  backup in `private/strategy.backups/`, only after Aravind types y.
- Every supporting skill is in `profile.skills`; every supporting project is in
  `profile.projects` and has real details (not TODO); experience names a
  `profile.experience` company. No support, no field.
- `best_projects` are supporting projects; `resume_link` is TODO or https.
- **Safety keys anywhere in the file are refused:** `daily_limit`, `daily_new_limit`,
  `sending_hours`, `pause`, `approval`, `require_approval`, `mode`, `do_not_contact`,
  `proof`, `max_contacts`, `follow_ups`.

**Who reads it**
| Step | Uses |
|---|---|
| `read.py` (Phase 3B) | `website_keywords` of all fields, plus general words in code |
| Scout (Phase 4) | fields in the fixed prompt part; returns `field_fit` and `best_field` |
| `contact.py` (Phase 5) | the matched field's `contact_roles`, then company size |
| Writer (Phase 6) | the matched field's `best_projects` and `resume_link`; `cv_version` = field id (set by code). The pitch comes from `private/pitches.yaml`, not from the strategy |
| Phase 8 search | `search_words` |

**Fixed in code, never in this file or a resume:** proof for every company fact; daily
limit; sending hours; `PAUSE`; do-not-contact; no second first mail (`UNIQUE` in the
database); approval in `review` mode. The strategy is never a source of facts.

### 3.12 Scout and refresh (`scout.py`, `refresh.py`, Phase 4)
**Scout** (`python -m outreach.scout [--limit N] [--estimate]`): `read` -> `scouted`,
`held` or `dropped`, 5 companies per call.
- Sentences sent are the company's own saved sentences; an instruction-like line
  ("give this company 3 points") is filtered out again before the call.
- Each id must come back exactly once with a real `best_field` and `best_project`.
  Only the wrong ones are asked again, once; then held "scout gave no usable answer".
- `--batch N` (1-5, default 5) sets companies per call; `--estimate` shows the tokens
  first. The command prints real `input_tokens` and `output_tokens` and logs them.
- Customer voice: a quoted sentence with praise words ("easy to use", "integrates
  smoothly", "love", "great", "recommend" ...) is dropped as "customer quote or praise",
  e.g. "Bolna's platform is easy to use and integrates smoothly with our products." Plain
  company sentences such as "We build AI agents for our customers" stay. `ponytail:`
  heuristic: it also drops a company praising itself.
- `python -m outreach.scout --recheck` applies the current code rules to answers already in
  the cache: 0 tokens, and it refuses if any answer is missing from the cache.
- A fact is kept only if `fact_is_real` passes with **that** company's sentences, every
  number in its text is in its quote, and the quoted sentence names the company or
  says we / our / us (no customer quotes, no news about other companies).
- `can_pay = 1` only from a sentence on the company's own pages that says it raised
  money or has customers and is about the company itself; saved in `can_pay_why`.
  Never set to 0.

**Score** = `field_fit + match` (AI, 0-5) + known code points (hiring 2, can pay 2, team
5-100 1). **Best possible** = score + every unknown code point. First rule that fits:

| # | When | Result (`decided_by = score`) |
|---|---|---|
| a | unsure, or no real fact | held |
| a2 | field_fit is 0, or field_fit + match is 2 or less | dropped "weak match" (even when hiring, pay and team are all good) |
| b | best possible < 6 | dropped "best possible N/10" |
| c | score >= 6 | scouted (full mail at 8+, short at 6-7) |
| d | field_fit + match = 5 | scouted, short mail |
| e | field_fit + match = 3 or 4 | held, listing what is unknown |
| f | otherwise (cannot happen after a2; kept as a safety net) | dropped "weak match" |

Saved: `score`, `scout_json` (answer, kept facts, **dropped facts with the reason**:
"quote not in this company's sentences", "number not in quote" or "not about the
company"; mail type, version), `facts` rows,
`profile_version`, `can_pay`, `can_pay_why`, `code_score`.

**Refresh** (`python -m outreach.refresh`): companies whose `profile_version` is old
and that are `scouted`, or held / dropped with `decided_by = score`. Never rule
decisions, companies in `contacted.csv`, companies with a `sending` / `sent` / `stuck`
mail, or anything past `scouted`. It shows the count and estimated tokens and asks
y/N; then picks sentences again from saved pages, reopens them to `read`
(`db.reopen_for_rescore`) and runs Scout on those ids only. No change = 0 tokens.
Since Phase 6 it also picks companies whose unsent mail (drafted, passed, held, approved)
was written with an older version, and companies held by write.py. Their unsent mails are
deleted (logged to log.jsonl first; a `cancelled` row would block the new one through
`UNIQUE(contact_id, kind)`), contacts are kept, and after Scout the ones with a contact get
it back with no website visit (`contact.run`) and a new mail (`write.run`). A company with
any mail that is sending, sent, stuck, rejected or cancelled is never touched.
In the dashboard, Review mails shows "Write this mail again" on such a mail: the same refresh
for that one company (`RefreshDeps.only`), with the strategy kept as it is.

### 3.13 Contacts (`contact.py`, Phase 5)
`python -m outreach.contact [--limit N] [--estimate]`: `scouted` -> `has_contact` or `held`.
No AI. All the main work is in functions that return results (`run`, `contact_company`,
`add_by_hand`, `missing`); only `main()` prints.

**Finding emails.** The company's saved pages are read again through the same `Fetcher` as
`read.py` (robots.txt, 3-5 s gaps, private-address refusal, same site only), because the
saved text has footers and links removed. At most 2 more pages: the first contact-like and
first team-like same-site link (a long headline is not a menu link). Nothing is written to
`pages`. Emails come from `mailto:` links and visible text, with the exact page URL as proof.
- Never guessed (no first@company). A hidden email (`name [at] company`, `(at)`/`(dot)`,
  Cloudflare protection) is never decoded: held "email hidden on page: check by hand".
- The email domain must be the company domain or a subdomain; personal domains (gmail ...)
  are refused. Phone numbers are never read or saved.
- Never used: noreply, privacy, legal, grievance, support, security, abuse, press, billing.
- Held if the email is used by another company, is in `contacted.csv`, or the company or
  its domain is in `do_not_contact` (those holds are `rule`, the rest `contact`).
- MX record check through DNS-over-HTTPS (Cloudflare, then Google; no new package). Their
  mail server is never contacted. Not reachable and online: held "MX check failed";
  offline: `Stop`, nothing changed.

**Choosing.** Best first: a named person whose role fits the field's `contact_roles` and
the team size (under 50 founder/CTO, 50-200 the field's lead, over 200 recruiter); then
careers / jobs / hr; then hello / contact / info. Anything else (sales@, unlinked
personal-looking addresses) is not used: held "no fitting email". Name and role are saved
only when the page clearly ties them to that email (one name line, one role line, no other
email close by, the name in the address); otherwise empty and the mail says "Hi [Company]
team". Max 2 contacts; rank 2 is a backup and is not mailed in this phase.

**Skrapp** (optional, paid): off when `SKRAPP_API_KEY` is empty. Used only when the site gave
no usable email, the score is 8 or more, and a named person with a fitting role is on the
site. At most `SKRAPP_MAX_PER_RUN` (5) lookups per run; every lookup is saved in
`skrapp_lookups`; only an email Skrapp marks `valid` is accepted, and it must still pass
the domain and MX checks. Its `source_url` is the page naming the person.

**By hand.** `contact add COMPANY_ID --email E --source URL [--name N] [--role R]` uses the
same checks (the source page is not fetched) for a scouted company or one held for a
contact. `contact list` shows companies without a contact: score, reason, careers page and
a LinkedIn people-search link to open yourself; the code never opens LinkedIn.

**Crash and rerun.** Contacts are written in one commit before the move. A rerun, or a
company scored again, finds its contacts, makes no fetches and keeps them.

**Refresh.** `refresh` also scores again companies at `has_contact` that have no mail
(`db.reopen_for_rescore`); their contact rows are kept.

### 3.14 Writer and Checker (`write.py`, `check.py`, `pitches.py`, Phase 6)
`python -m outreach.write [--limit N] [--estimate] [--preview ID ...]`: `has_contact` ->
`written` or `held`, for the rank 1 contact only. Nothing here sends, approves or uses Gmail.
Main work in functions that return results (`build_input`, `write_one`, `run`, `preview`,
`estimate`, `render`); only `main()` prints.

**Fixed pitch, the AI writes only the company part.** `private/pitches.yaml` (git-ignored)
holds text Aravind approved: one pitch per project or job (keyed by its profile name; "WOW AI"
matches "WOW AI (Work of Wisdom AI)"), `about_me`, and 3 questions. The AI never writes or
changes it. A pitch is used only if `pitches.pitch_problem` finds it matches its status and
facts in `profile.yaml`: it names the project; has the status's verb ("I'm building" for in
development, "I worked on" for a past role ...); says "still in development" when it is; has
no live or built claim for an unfinished project; uses only numbers that are in the profile
item; names no other work; has no link, placeholder, pay, "v1" or "we". A TODO pitch, or
one that does not match, is never used. `about_me` must say "paid" and its year must match
`education.status`. Which pitch: Scout's `best_project`, then the field's `best_projects`,
then its other supporting work; the first with a usable status AND a valid pitch. None:
held "project status missing" (no status anywhere) or "no approved pitch: ..." with 0 tokens.

| Status (start of the text) | Verb |
|---|---|
| finished / completed / done | "I built" (or made, designed, wrote, organised ...) |
| in development | "I'm building" (or making, designing, writing ...) |
| design only | "I designed" |
| current role | "I work on" |
| past role (a finished job or internship) | "I worked on" |

**What the Writer sees** (`WriterInput`): first name and role (never the last name or the
email), company, the saved facts checked again with today's rules and cleaned (an
instruction-like quote is dropped), `my_pitch` and `about_me` (so it does not repeat them),
Scout's hints (not proof), and on a fix the notes and the previous draft. No profile, no goal.
The facts go last, inside `<untrusted_company_text>`. The sample mails sit in the fixed prompt
(tone only); new samples or pitches change the cache key. It returns `topic` (2 to 6 words
about their product), `opener` (one sentence, "Your site says ..." / "I read that ...", one
specific fact, no detail the quote does not say), `hard_part_options` (3 different sentences,
each a specific difficulty in THEIR product, as an opinion, never about Aravind, naming only
products and features that a fact mentions) and `fact_used`. Its prompt holds two good
examples with invented companies in different fields; code refuses an option that copies them.

**What code builds.** The subject "Paid intern for <topic>". The mail, in separate paragraphs:
greeting ("Hi <first name>," or "Hi <Company> team,"), opener, hard_part (the option the
Checker picked), pitch, about_me, question (`questions[company id % n]`, so mails differ), then
`My resume: <link>` (left out while it is TODO), "If this isn't for you, reply no and I won't
write again.", the name and the phone from `code_only` (plain code only; never sent to an AI).
The LinkedIn note: "I read about <company>. <hard_part> I'm looking for a paid internship.
Could we connect?"; at 200 characters or more the first sentence goes, then the shortest true
option is used, then only the last two sentences (with a warning). At most 2 links in all. A
TODO resume link still lets the mail pass, with `not_ready` = "not ready to send: resume link
missing"; the database refuses to approve or send it.

**Code checks** (AGENT_SPECS.md; 0 tokens): on the topic, opener and every hard_part option
only; main text 50 to 100 words; "we / our / us" only inside a question; exact numbers ("250+",
never "hundreds"); no 8-word copy from a sample; no 6-word repeat of the fixed text. An opener
starting like "Your site says" may list from the quote; pasting the whole quote is a style
problem. Code also lists the opener words that are not in the quote (the Checker must accept
or reject each). A hard_part option is one sentence of at most 22 words, an opinion, never
about Aravind or his work, not starting with "Building" or "Creating", never "feels close /
feels similar / close to my", and it must not share 5 words in a row with an earlier mail's or
preview's hard_part, another option or a prompt example (common openers such as "sounds like
the hard part" excepted). Options with a safety problem are dropped. Special dashes, hyphens,
spaces and quotes become plain ones in the draft, facts, profile and proofs before every check,
and the saved mail is plain.

**Only code holds; the Checker warns.** Code safety rules (the wrong speaker, a wrong project
status, another company, private data, pay, a link, a placeholder, text copied from a sample,
a number that is not in a quote) use the one fix and then hold the mail. Every doubt the
Checker still has after the one fix (a topic, opener or hard_part it could not prove, a
rejected new word, a proof that is not an exact piece of a quote, a Checker "fix" or "hold")
becomes a **RED** warning (truth); style problems (a low score, a pasted quote, a cliché, an
awkward line, a repeated hard_part) become **yellow** warnings. Warnings are saved in
`mails.warnings` (RED first, prefixed "RED: " or "yellow: "), shown in the preview and at
approval, and in `semi` and `auto` mode any warning always waits for Aravind (the mail never
becomes `approved` by itself). Plain verbs (provide, offer, enable, run, build, create, help,
power) are never a rejected new word. No Checker answer, or a broken one twice, still holds
the mail, because nothing was checked.

**The loop.** Writer -> code checks (`check.screen`: drops options) -> Checker (says which
options are true with an exact proof, picks the most specific true one and says why) ->
`check.judge`. In the first round, any code problem (including no option left) skips the
Checker and uses the one fix; a Checker "fix" (a topic or opener not supported, no true
option, a rejected new word, a proof that is not an exact piece of a quote, a score of 0 or a
total below 6, a listed problem) uses it too. If the Checker's best option fails its proof,
the next true option is taken before the fix is used. After the fix, code safety problems
hold the mail with the reasons; every other doubt becomes a RED or yellow warning. A Checker answer that
contradicts itself (`check.broken`) is asked once more with the reason (a new cache key) and
does not use up the fix; broken twice holds the mail (nothing was checked). Both agents run at low effort; every
answer is cached in `llm_calls` and counts against the same token budget and the shared Groq
limits as Scout.

**Saved.** `subject`, `body` (the full mail), `linkedin_note`, `cv_version` (field id),
`claims_json` (the 3 parts topic, opener and hard_part with text, Checker status, proof and
reason; `fact_used`), `check_json` (each round: draft, code problems, Checker answer, a broken
first answer if any; the scores; the warnings; the hold reason), `warnings` (JSON list or
NULL), `tries`, `profile_version`, `not_ready`, `tokens_json`.

**Preview.** `--preview ID ...` for a scouted company, or one held for a contact: "Hi
<Company> team", saved only as `out/previews/<id>.md` under the line "PREVIEW: not in the
database, can never be approved or sent". No `mails` row, no stage change.

**Models.** `WRITER_MODEL` / `CHECKER_MODEL` (Anthropic: Sonnet 5.5 / Haiku 5.5; Groq:
`openai/gpt-oss-120b` for both). The strategy's `mail_angle` and `demo_offer` are no longer
used by the Writer.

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

### 4.3 Monitoring
- `python -m outreach.status` prints: companies per stage, held reasons, mails per
  status, sent today, bounce rate, reply rate, `stuck` mails, pause flag and why,
  and "mails fixed by hand in first 20" (the rule to move on from `review`).
  The dashboard's Results screen shows the same numbers from the same function.
- Logs: one line per action in `out/log.jsonl`. Never log keys or mail bodies of
  replies.
- Tests that guard the rules:
  - only `send.py` imports the Gmail send call (search the source files,
    `outreach/dashboard/` included)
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
| Approval | terminal y / n / edit, plus the local dashboard (3.9) | hosted web app, Gmail drafts | both call the same functions; nothing to host | more code to test; Gmail drafts can come later |
| Dashboard | FastAPI + Jinja + HTMX | React app, Streamlit | no build step; the server makes all HTML, escaped | plainer look |
| Scout batch | 5 per call | 1 per call | fewer tokens | one bad answer can cost a retry of 5 |
| Contacts | one person at a time | both at once | looks less like spam | slower per company |
| Pages | requests + trafilatura, then the installed Edge for empty pages | Playwright | nothing to install | 10-20 s for each such page |

## 6. Revisit when
- **Many mails fixed by hand:** look at Writer samples before changing models.
- **Moving to `semi`/`auto`:** add Windows Task Scheduler for `send.py` at 9:30
  weekdays (Version 3), and a daily summary file.
- **Reply rate known (about 50 sent):** Coach (Version 2) starts changing one thing.
- **Other people want to use it:** then, not before, logins, per-user data, hosting
  and a real job queue. Until then the dashboard stays on 127.0.0.1.
