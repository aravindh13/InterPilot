# Project context

Decisions from the planning chat on 17 Dec 2026.

## Goal
- Get a **paid** internship: Agentic AI / Full Stack / ML intern.
- Region, roles and pay: see "Decisions" below.
- Second goal: a strong portfolio project for Agentic AI roles.

## Decisions (confirmed by Aravind, 17 Dec 2026)
| Question | Choice |
|---|---|
| Region | Chennai, Bengaluru, Puducherry, Coimbatore, then remote (changed 17 Dec 2026). Still a setting (`REGION` in `.env`). |
| Roles | Agentic AI Intern, Full Stack Intern, ML / Research Intern |
| Pay, only if asked | Rs 5,000-40,000 a month |
| Daily limit | 5 new mails a day in week 1; never over 25 a day in total (new + follow-ups) |
| Second person at a company | only if the first does not reply |
| Opt-out line | yes: every first mail ends with "reply no and I won't write again". It counts toward the 120 words. |

## Channels
| Channel | Pipeline does | Aravind does |
|---|---|---|
| Email | find, write, check, send, one follow-up | approve, answer replies |
| LinkedIn DMs and requests | write note (under 200 characters) and message | send by hand |
| LinkedIn posts (later) | draft, publish through official "Share on LinkedIn" API | approve each |
| Naukri / Internshala | read job alert emails, draft answers | apply by hand |

LinkedIn bans automation tools and can restrict accounts. Free accounts get only a few
connection notes a month (its help pages say 3 in one place, 5 in another).
Naukri's terms list automated crawling as not allowed.

## Flow
```
Finder > Cleaner > Page Reader > Sentence Picker > SCOUT > Contact Finder
  > WRITER > CHECKER (max 1 fix) > Aravind approves > Sender > Tracker
Later: REPLY READER, COACH (weekly)
```
Capitals = AI agent. Everything else is plain code. The manager is code too, because
the order of steps never changes.

## Reused projects (both MIT, code was read on 17 Dec 2026, neither was run)

### career-ops - https://github.com/career-ops-hq/career-ops (v2.0.0, Node >=22.19)
Already has:
- `company-funded.mjs`: recently funded companies
- `providers/internshala.mjs`, `providers/wellfound.mjs`: job sources (no Naukri)
- `modes/email.md`: drafts cold emails, never sends
- `modes/contacto.md`: LinkedIn message drafts
- `modes/followup.md`, `modes/reply-watch.md`: for tracked job applications
- `plugins/gmail`: read-only ingest. `plugins/apify`: job source
- tailored CV and PDF: `generate-pdf.mjs`, `verify-cv-facts.mjs`, `verify-ats.mjs`
- user files that survive updates: `cv.md`, `config/profile.yml`, `modes/_custom.md`,
  `plugins.local/`

Its rules: never submit or send, no mass applications. So sending stays in our folder.
It has a TRADEMARK.md; read it before using its name publicly.

### google-maps-scraper - https://github.com/gosom/google-maps-scraper
- `-json -results file.jsonl -email -depth 1 -exit-on-inactivity 3m`
- Useful output fields: `title`, `category`, `address`, `web_site`, `phone`, `emails`
- Scraping Maps may break Google's terms and can get the IP blocked. Backup only.

## Data sources (check free limits at sign-up)
| Need | First choice | Then |
|---|---|---|
| Companies | Outscraper Maps (first 500 free) | Apify ($5 monthly credit), then maps-scraper |
| Funded startups | career-ops, Inc42, Entrackr, YourStory | |
| Website text | requests + trafilatura; the installed Edge or Chrome for JavaScript sites | Playwright |
| Emails | company website, job post | Skrapp (50 free credits, founders only) |

Outscraper lists API access clearly only on paid tiers. If the free tier has none,
export a CSV and import it. Outbound.com was checked and rejected: it is a marketing
service, not an email tool.

## Filtering
**Round 1, code:** drop wrong region without remote, dead site, training institutes,
pay-to-intern, unpaid, duplicates, already contacted, own employers and their clients.

**Round 2, score out of 10**
| Check | Points | By |
|---|---|---|
| Fits a `strategy.yaml` field (`field_fit`) | 3 | Scout |
| Matches Aravind's work | 2 | Scout |
| Hiring now or intern role | 2 | code |
| Can pay: funding, customers, stipend | 2 | code |
| Team of 5-100 | 1 | code |

Code scores first and drops clear misses. If unsure, send to Scout, do not drop.

**Round 3 (as built in Phase 4, SYSTEM_DESIGN.md 3.12).** Score = field_fit + match +
known code points; best possible = score + every unknown point. First rule that fits:
unsure or no real fact = hold; **field_fit 0, or field_fit + match of 2 or less = drop
"weak match", even when hiring, pay and team size are all good**; best possible below 6
= drop; score 6+ = scouted (8-10 full mail, 6-7 short mail); field_fit + match = 5 =
scouted with a short mail; field_fit + match = 3 or 4 = hold and list what is unknown. Unknown pay stays unknown: `can_pay` is 1 only when the company's own page says
it raised money or has customers (that sentence is saved), never 0 from missing data.
Another company's funding news does not count.

## Who to contact
First the matched field's `contact_roles` in `private/strategy.yaml`, then company size:
under 50 people: founder or CTO; 50-200: the field's lead (engineering, AI, vision, ML);
over 200: recruiter.
Work contacts only; no personal numbers or bought lists.
With no name: "Hi [Company] team".
As built in Phase 5 (SYSTEM_DESIGN.md 3.13): emails only from the company's own pages
(mailto or visible text, with the page URL as proof), never guessed, a hidden email is held,
the domain must match and have an MX record. Best first: a named person with a fitting
role, then careers/jobs/hr, then hello/contact/info. Never noreply, privacy, legal,
grievance, support, security, abuse, press or billing. Skrapp only with a key, for a score
of 8+, max 5 lookups a run.

## Sending
- Gmail API from a personal Gmail, not an EQOVE, WOW AI or college address.
- New mails a day: week 1 = 5, week 2 = 10, week 3 on = 15. Max 25 in total.
- Monday-Friday, 9:30-11:30 IST, random 5-10 minute gaps.
- One follow-up after 4-5 days in the same thread.
- First mail: link the resume, do not attach it. Max 2 links. Main text 50 to 100 words,
  subject at most 60 characters. Everything about Aravind (pitch, about_me, question) is fixed
  text he approved in `private/pitches.yaml`; the AI writes only the company part. Code adds
  the resume link, "If this isn't for you, reply no
  and I won't write again", the name and the phone. A mail without a resume link is "not
  ready to send" and cannot be approved.
- Stop everything if more than 5% bounce, Gmail warns, or `PAUSE` is on.
- 50 sent with no replies: fix the mail or list before sending more.

| Mode | Meaning |
|---|---|
| `dry-run` | nothing is sent |
| `review` | Aravind approves each (first 20) |
| `semi` | sends itself, daily summary (next 30) |
| `auto` | sends itself, only held mails and replies need him |

Move on only if 2 or fewer of the first 20 mails needed fixing.

## Strategy follows the resume (17 Dec 2026)
`private/strategy.yaml` holds 1-3 target fields made from `profile.yaml`: which companies
to find, which website words matter, who to contact and how to pitch. It changes when the
resume changes. Each field must name the profile skills and projects that support it.

It can never change these safety rules, which are fixed in code:
- every company fact needs an exact quote and a URL
- the daily limit and the sending hours (Mon-Fri 9:30-11:30 IST)
- `PAUSE`
- the do-not-contact list
- no second first mail to the same person
- approval of every mail in `review` mode

## Engineering ideas used
- **Context:** each agent sees only what it needs. Fixed rules and samples first,
  company details last, so prompt caching works.
- **Harness:** limited tools, strict JSON, guards, retries, logs, 20-company test set.
- **Loop:** every loop has a stop condition. Writer-Checker runs at most one fix.
- **Tokens:** code first, only 5-8 sentences to Scout, 5 companies per call, cache results.
  Rough guess for 100 companies: 17k scoring + 60k for 20 mails. Not measured.
- **Providers:** `LLM_PROVIDER` = `anthropic` or `groq`. Groq's free plan (10 calls and
  8K tokens a minute, 100 calls and 200K tokens a day, counted in one shared file `out/llm_usage.db`) with `openai/gpt-oss-120b` for every
  agent is the default while there is no Anthropic credit. See SYSTEM_DESIGN.md 3.4.
- **Models:** small (Claude Haiku 5.5) for Scout, Checker, Reply Reader; stronger
  (Claude Sonnet 5.5) for Writer, Coach and the strategy suggestion. Scout and strategy
  models are settings (`SCOUT_MODEL`, `STRATEGY_MODEL`); `MAX_TOKENS_PER_RUN` caps one
  command (default 100,000).

## CV versions
One per field in `private/strategy.yaml` (`cv_version` = the field id). Today: AI agents,
Computer vision, Applied ML (17 Dec 2026).
A fully tailored CV only for real job posts. One column, one page, selectable text.

## Open items
- Resume PDF, GitHub link, demo link
- Outscraper, Skrapp and AI keys; Gmail API credentials
- 3 sample mails Aravind likes
- Weekly hours available, given WOW AI and NEVAR
- Is the name InternPilot free? Not checked
