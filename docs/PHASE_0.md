# Phase 0 - Get ready

No pipeline code in this phase. Set up the laptop, your details and the accounts, so
later phases do not get stuck.

**Must finish before Phase 1:** parts 1 and 2. The rest can be done while you build.

## 1. Check your tools (10 min)

Run in PowerShell:
```powershell
python --version
git --version
claude --version
```

| Tool | Need | If missing |
|---|---|---|
| Python | 3.11 or newer | python.org, tick "Add Python to PATH" |
| Git | any recent version | git-scm.com |
| Claude Code | any recent version | `npm install -g @anthropic-ai/claude-code` (needs Node.js) |

Not needed now: Docker, career-ops, maps-scraper.

- [x] All three commands show a version (Python 3.13.7, Git 2.52, Claude Code 2.1.76)

## 2. Set up the project (10 min)

```powershell
cd D:\project\InternPilot
python -m venv .venv
.\.venv\Scripts\Activate.ps1
Copy-Item .env.example .env
git init
git check-ignore .env private/profile.yaml
```

The last command must print both names. That means Git will never upload your keys or
private details. If a name is missing, fix `.gitignore` before any commit.

If PowerShell blocks the activate line, run this once, then try again:
```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

Then save the plan:
```powershell
git add .
git status
git commit -m "Project plan"
```
Look at `git status` before the commit: `.env` and `private/` must not be listed.

- [ ] `(.venv)` shows in the terminal
- [x] `.env` exists with `MODE=dry-run`
- [x] `.env` and `private/` are ignored by Git
- [x] First commit is done

## 3. Fill in `private/profile.yaml` (30 min) - before Phase 6

The Writer can only use what is in this file, so this decides how good the mails are.

- [ ] Email, phone, GitHub, LinkedIn
- [ ] Skills you can explain in an interview
- [ ] Education
- [ ] Hours a week you can give
- [ ] NEVAR and WOW AI status is correct
- [ ] Best 3 projects filled in like this:

```yaml
  - name: Predictive maintenance
    details: what it does, in one line
    tools: [Python, ...]
    result: a real number, or leave this out
    status: finished / in development
    link: https://github.com/...
```

Use only real numbers.

## 4. Proof of work (1-2 hours) - before Phase 9

- [ ] Resume PDF: 1 page, selectable text, opens from a link without login
- [ ] Demo video: 2 minutes, one project really working
- [ ] GitHub: best 3 repos have a README with a picture

## 5. Three sample mails (20 min) - before Phase 6

- [ ] Pick or edit 3 mails from `private/targets-and-drafts.md` until they sound like you
- [ ] Save them as `samples/1.txt`, `samples/2.txt`, `samples/3.txt`
- [ ] Change real names to [Name] and [Company], because `samples/` is not private

## 6. Accounts and keys

Put keys only in `.env`. Never paste them in a chat, a screenshot or GitHub.

| Account | For | Needed before |
|---|---|---|
| Anthropic API, with a low monthly spend limit | Scout, Writer, Checker | Phase 4 |
| Skrapp (optional) | founder emails | Phase 5 |
| Outscraper | company list | Phase 8 |
| Google Cloud, Gmail API on a personal Gmail | sending | Phase 9 |

A Claude chat plan and an Anthropic API key are usually billed separately. Check the
price before adding money.

## 7. Decisions

These are the defaults. Change any you do not like.

| Question | Default | Your choice |
|---|---|---|
| Region | Chennai, then Bengaluru, then remote | default |
| Roles | Agentic AI Intern, Full Stack Intern | + ML / Research Intern |
| Pay, only if asked | Rs 25,000-40,000 a month | Rs 5,000-40,000 a month |
| Daily limit | 5 new mails in week 1; never over 25 in total | default |
| Second person at a company | only if the first does not reply | default |
| Add "reply no and I won't write again" | yes | default |

- [x] Decisions checked (copied to `CONTEXT.md`, 17 Dec 2026)

## Phase 0 is done when

- [ ] Parts 1 and 2 are fully ticked
- [ ] Decisions in part 7 are checked
- [ ] You have a date for finishing parts 3 to 6

## Let Claude Code check it

```
Read docs/PHASE_0.md. Check parts 1 and 2 on this computer and fix only what is missing.
Never print the contents of .env. Copy my choices from part 7 into docs/CONTEXT.md.
List what is still TODO in private/profile.yaml. Do not write pipeline code. Then stop.
```

Next: Phase 1 in `docs/PHASES.md`.
