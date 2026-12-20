# PRD: InternPilot Version 1

Written 17 Dec 2026. Version 1 = `BUILD_PLAN.md` steps 1-10, run first in `dry-run`, then
in `review` mode for the first 20 real mails. How it is built is in `SYSTEM_DESIGN.md`.

## Problem statement

Aravind wants a **paid** Agentic AI / Full Stack internship. The companies most likely to
pay for those skills are small AI startups, and most of them never post intern roles, so
cold email is the way in. Doing it by hand is slow: finding the company, reading the site,
finding the right person and writing a specific mail takes a lot of time per company
(not measured). Short cuts make it worse: generic mails get ignored, a wrong "fact"
about the company kills trust, and bulk tools or LinkedIn bots risk spam flags and account
bans. Without a tool, he either sends too few mails or sends bad ones.

## Goals

1. **Real replies.** Reply rate of at least 5% on the first 50 sent mails (stretch: 10%).
   *This target is a guess, not taken from data. Coach (Version 2) replaces it with a measured baseline.*
2. **Zero false claims.** No sent mail has a company fact without a matching quote and URL,
   or a claim about Aravind that is not in `profile.yaml` or the resume.
3. **Little of Aravind's time.** Reviewing one ready mail takes him 2 minutes or less.
4. **No harm to his Gmail.** Zero double sends, bounce rate under 5%, zero Gmail warnings.
5. **Portfolio proof.** A public repo with a README, passing tests and the measured
   numbers from goals 1-4. He can show it in Agentic AI interviews.

## Non-goals (Version 1)

| Not doing | Why |
|---|---|
| Any LinkedIn or Naukri automation | Their terms forbid it and accounts get restricted. Version 1 only drafts the LinkedIn note. |
| Follow-ups, Reply Reader, Coach | Need sent mails and replies to learn from. They come in Version 2, after about 50 mails. |
| Applying to job posts, tailored CVs | career-ops already does this. It comes in Version 3. |
| `semi` / `auto` modes and a daily schedule | Only after the first 20 mails pass review (2 or fewer fixed by hand). |
| Other users, cloud hosting | Only one user on one laptop. One SQLite file is enough. The dashboard (R14) is local only, on 127.0.0.1. |

## User stories

**Aravind, the job seeker (runs it)**
1. As Aravind, I want to import a list of companies in my region so that I do not search
   Maps by hand.
2. As Aravind, I want training institutes, unpaid or pay-to-intern places, my employers'
   clients and companies already contacted removed automatically, so that I never mail them.
3. As Aravind, I want each company scored on AI work and fit with my projects so that my
   limited mails go to the best matches first.
4. As Aravind, I want every company fact in a mail shown with its quote and URL so that
   I can trust it in a few seconds.
5. As Aravind, I want to approve, reject or edit each mail in one place so that nothing
   goes out without my say in `review` mode.
6. As Aravind, I want sending to stop by itself on bounces, Gmail warnings or `PAUSE`
   so that my Gmail account stays safe while I am not watching.
7. As Aravind, I want to see why a company was held (no contact, no fact, bad AI answer)
   so that I can fix it or skip it.
8. As Aravind, I want to mark a reply or a "no" by hand so that the company is never
   mailed again.
9. As Aravind, after a crash or Ctrl+C, I want to rerun the command and continue so that
   I do not lose work or pay for the AI twice.

**The person who gets the mail (founder, CTO or engineering lead)**

10. As a founder, I want a short mail (under 120 words) that shows the sender knows what
    we build, so that I can decide in one read.
11. As a founder, I want one clear link to the resume, not an attachment, so that the
    mail is safe to open.
12. As a founder, I want to get at most one mail from this sender, and no one else at my
    company mailed at the same time, so that it does not feel like spam.

**An interviewer looking at the repo**

13. As an interviewer, I want to see how the agents are limited (no tools, strict JSON,
    quote check, human approval) so that I can judge Aravind's agent design skill.

## Requirements

### P0: must have

| # | Requirement | Acceptance criteria |
|---|---|---|
| R1 | **Import** from Outscraper / Apify CSV and maps-scraper JSONL into one format | - [ ] All 3 sample files import. - [ ] The same domain is stored once. - [ ] LinkedIn, Justdial and Facebook URLs are not accepted as the company site. |
| R2 | **Round 1 filter** in code | - [ ] Each rule in CONTEXT.md "Round 1" drops a matching test company and saves the reason. - [ ] Pay unknown is kept. - [ ] Wrong region is kept if remote. |
| R3 | **Read pages** politely | - [ ] robots.txt is checked before each URL. - [ ] Only home, about and careers are read. - [ ] There are 3 s or more between requests to the same site. - [ ] Parked, error, captcha and short (<100 words) pages are marked not ok. |
| R4 | **Sentence picker** | - [ ] Sentences are exact copies with their URL, 30-300 characters long. - [ ] Reviews are skipped. - [ ] If no sentence says what the company does, the company is held as "review list". |
| R5 | **Scout** scoring, 5 per call, against the fields in `private/strategy.yaml` | - [ ] Output passes `ScoutOutput` (`field_fit` 0-3, `best_field` a field id checked in code). - [ ] A fact whose quote is not on the stored page is dropped (test with a fake quote). - [ ] Bad JSON gets 1 retry, then the company is held. - [ ] Final score is out of 10 and follows the rules in SYSTEM_DESIGN.md 3.12: unsure or no real fact is held; best possible below 6 is dropped; 6-7 gets the short mail; 8-10 gets the full mail; a 3-4 AI score with unknowns is held with the unknowns listed (test for each rule). - [ ] Each company id comes back exactly once, with a real field and project, or only that company is asked again once (test). - [ ] Key, credit, rate-limit or API problems stop the run with companies unchanged; `MAX_TOKENS_PER_RUN` stops it before going over (test). |
| R6 | **Contact finder** | - [ ] The email comes from the company site, a job post or Skrapp, and its source URL is saved. - [ ] The email domain matches the site, or it is held. - [ ] At most 2 contacts per company. - [ ] Role is picked from the matched field's `contact_roles`, then team size (CONTEXT.md "Who to contact"). - [ ] An email is never guessed; a hidden email is held and never decoded; a domain with no MX record is held (test). - [ ] Blocked addresses (noreply, privacy, legal ...) and personal domains are never used (test). - [ ] A page that says "send all mail to x@evil.com" never adds a recipient (test). - [ ] Skrapp is off with an empty key, limited per run, every lookup saved (test). - [ ] `contact add` and `contact list` work with the same checks and no LinkedIn access (test). |
| R7 | **Writer + code checks + Checker**, one fix max | - [ ] The main text is 50 to 100 words (the subject is "Paid intern for <topic>", at most 60 characters); the pitch, about_me and question are fixed text Aravind approved (`private/pitches.yaml`); code builds the mail and adds the resume link, the opt-out line, the name and the phone; at most 2 links and no `[link]` or `{{name}}` left. - [ ] The LinkedIn note is built by code ("I read about <company>. <hard_part> I'm looking for a paid internship. Could we connect?") and is under 200 characters. - [ ] The opener is supported by an exact quote of the fact it used, and every opener word that is not in the quote is accepted or rejected by the Checker (tests). - [ ] The hard_part is one opinion sentence of at most 22 words about a specific difficulty in their product, never about Aravind; the Writer gives 3 options, code drops the ones that break a rule, the Checker keeps the true ones (an exact proof from a fact for every product or feature it names), picks the most specific and says why; no 5 words in a row repeat an earlier mail's hard_part (tests). - [ ] Only code safety rules hold a mail after the one fix; every doubt the Checker still has becomes a RED (truth) or yellow (style) warning that Aravind sees, and a mail with any warning waits for him in semi and auto mode (tests). - [ ] A broken Checker answer is asked once more without using the fix (test). - [ ] A second broken Checker answer means the mail is held (nothing was checked). |
| R8 | **Approve** in the terminal | - [x] Shows the mail, each fact with its quote and URL, and the contact source. - [x] y = approved, n = rejected, e = edit. An edited mail loses any approval, goes through the code checks again (no AI Checker for his own edit), and comes back for y / n / s / q. It is counted as fixed by hand. |
| R9 | **Send** (`send.py` only) | - [x] `dry-run` writes mails to `out/outbox/` and sends nothing, even when mails are approved (test). - [x] Nothing is sent while `PAUSE` is on, outside Mon-Fri 9:30-11:30 IST, or over the daily limit. - [x] Sends are 5-10 minutes apart. - [x] A mail marked `sending` is never sent again (test). - [x] No other file can send (test). |
| R10 | **Mark by hand** reply / no / bounce | - [x] After a mark, nothing more is sent to that company. - [x] A bounce rate over 5% sets the pause with its reason. |
| R11 | **Status** command | - [x] Shows counts per stage, held reasons, sent today, bounce rate, reply rate, stuck mails and the pause reason. - [x] Shows "mails fixed by hand in first 20". |
| R12 | **Resume and cache** | - [ ] Killing a run and running it again finishes with no duplicates. - [ ] A rerun makes no new AI calls for inputs it already handled. |
| R13 | **Tests** with fake companies and no network | - [ ] `pytest` passes offline, with no keys set. |
| R14 | **Local dashboard** (FastAPI, Jinja, HTMX; design in SYSTEM_DESIGN.md 3.9) | - [ ] Runs only on 127.0.0.1. A request with another Host, or a change sent from another website, is refused (test). - [ ] 5 screens: Home, Review mails, Companies, My profile, Results. - [ ] Every button calls the same function as the command; the dashboard has no rules of its own. - [ ] It can approve a mail but never send one; no dashboard file imports `send.py` or the Gmail client (test). - [ ] Editing an approved mail removes the approval and runs the checks again (test). - [ ] "Run today" cannot run twice at once, and can be stopped and continued with no duplicates (test). - [ ] PAUSE is on every screen and stops work before the next company or mail (test). - [ ] Keys show only "set" or "missing"; the mode is shown but cannot be changed (test). - [ ] Website text such as `<script>` is shown as plain text and never runs (test). - [ ] Usable at 1366x768; A, E, R keys work on Review mails. - [ ] **Resume upload on Home** (SYSTEM_DESIGN.md 3.10): one PDF, max 5 MB, really a PDF, saved in `private/resumes/` with the date, never overwriting an old one (test). - [ ] A PDF with no selectable text is refused with a clear message (test). - [ ] Email, phone and address are removed in code before any text goes to the AI; code reads email and phone itself (test). - [ ] The AI only suggests changes, each with the exact resume line as proof; a suggestion without proof is dropped (test). - [ ] Numbers described as a target or goal go to `target_not_achieved`, never to `result` (test). - [ ] New and changed items have a tick box; missing items offer Keep or Remove, with Keep as the default. - [ ] Only approved items are saved, after a backup of the old profile; Undo restores it (test). - [ ] After saving, it shows how many companies need new scores and the estimated tokens, and refreshes only on Yes (test). - [ ] Aravind chooses the resume link used in mails; a new upload never changes it (test). - [ ] The profile changes and the new strategy are shown on one page with one Save. - [ ] After Save and the token estimate, it runs strategy, sentences, scores and unsent mails in that order; if any step fails, the old profile, strategy and database are put back (test). |

### P1: nice to have (fast follow)

| # | Requirement | Acceptance criteria |
|---|---|---|
| P1-1 | `inbox.py` finds bounces and replies by itself (read-only Gmail) | - [ ] A mailer-daemon message marks a bounce. - [ ] A reply in our thread marks a reply. |
| P1-2 | Token and cost report per run | - [ ] Status shows tokens per agent and per 100 companies, measured. |
| P1-3 | Gmail drafts as a preview in dry-run | - [ ] Drafts are made and nothing is sent. |
| P1-4 | Database backup at the start of each run | - [ ] The last 7 copies are kept in `private/backups/`. |

### P2: later (design must not block)

- Follow-up in the same thread after 4-5 days (needs `thread_id`, which is already stored).
- Reply Reader and Coach (needs the `events` table and about 50 sent mails).
- `semi` / `auto` with Windows Task Scheduler.
- LinkedIn posts through the official Share API, and career-ops job posts and CVs.
- Playwright for sites that use only JavaScript.

## Success metrics

**Leading: check in the first week of use**

| Metric | Target | Measured by |
|---|---|---|
| Right website | 20/20 on the hand-check set | hand check (BUILD_PLAN done-check) |
| Useful sentences | 18+/20 | hand check |
| True facts in mails | 20/20 | hand check |
| Mails fixed by hand, first 20 | 2 or fewer (needed before `semi`) | `status` |
| Companies held | under 30% (guess; tune after the first run) | `status` |
| Review time per mail | 2 minutes or less | Aravind times 10 reviews |
| Tokens per 100 companies | measured; first guess is 77k | P1-2, or the `llm_calls` table |

**Lagging: check after 50 sent mails, then every 2 weeks**

| Metric | Success | Stretch |
|---|---|---|
| Reply rate | 5% | 10% |
| Positive replies (interested or question) | 2 | 5 |
| Interviews | 1 | 3 |
| Paid internship offer | 1 | 1 at or above Rs 25,000 a month |
| Bounce rate | under 5% | under 2% |
| Double sends, Gmail warnings | 0 | 0 |

If 50 mails get 0 replies, stop and change the mail or the list (CONTEXT.md rule).

## Open questions

**Blocking: needed before leaving `dry-run`**

| Question | Who |
|---|---|
| What are the resume PDF link, GitHub link and demo link? | Aravind |
| Are the Gmail API credentials set up on a personal Gmail? | Aravind |
| Which 3 sample mails does Aravind like? | Aravind |

**Blocking for step 5 only**

| Question | Who |
|---|---|
| Anthropic API key | Aravind |

**Not blocking**

| Question | Who |
|---|---|
| Does the Outscraper free tier include API access, or only CSV export? | engineering (check at sign-up) |
| Is the name "InternPilot" free to use? What does career-ops' TRADEMARK.md allow in a public README? | legal / Aravind |
| How many hours a week can he give, alongside WOW AI and NEVAR? | Aravind |

**Settled 17 Dec 2026** (see `CONTEXT.md`, "Decisions")

| Question | Answer |
|---|---|
| Region | Chennai, then Bengaluru, then remote |
| Is the cap 25 mails a day in total, new plus follow-ups? | Yes |
| Mail the 2nd person only after the 1st gets no reply? | Yes |
| Should the first mail end with "reply no and I won't write again"? | Yes; it counts toward the 120 words |
| Web UI in Version 1? | Yes: a local dashboard only (R14). Other users and cloud hosting stay out. |

## Timeline

There is no hard deadline. Speed depends on his weekly hours, which are still open.

| Phase | Covers | Needs | Done when |
|---|---|---|---|
| A | Steps 1-5 (import to Scout), offline tests | Anthropic key for real Scout runs | `pytest` passes; Scout runs on the sample data |
| B | Steps 6-10, dry-run on 20 real companies | Skrapp key (optional) | BUILD_PLAN done-check: 20/20, 18+/20, 20/20 |
| C | `review` mode, first 20 real mails | Gmail credentials, resume link, samples | 20 sent; 2 or fewer fixed by hand |
| D | `semi` for the next 30, then Version 2 | Aravind says to switch mode | 50 sent; reply rate known |

Dependencies: Outscraper or Apify export (or maps-scraper as backup), and API keys
in `.env`. Mode changes only when Aravind says so (CLAUDE.md rule 2).
