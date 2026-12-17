# Build plan

```
InternPilot/
  career-ops/      cloned, never edited
  maps-scraper/    cloned, never edited (backup)
  outreach/        our Python code
  samples/         3 mails Aravind likes
  private/         profile, drafts (not in git)
```

## Version 1
1. [ ] Python project, `schemas.py`, config loading, logging, `tracker.db` (SQLite)
2. [ ] `find.py`: import Outscraper / Apify / maps-scraper files into one format
3. [ ] `clean.py`: round 1 filter
4. [ ] `read.py`: robots.txt, retries, page text, sentence picker
5. [ ] `scout.py`: batched scoring and quote check
6. [ ] `contact.py`: emails from site, optional Skrapp, verification
7. [ ] `write.py`, `check.py`: one-fix loop
8. [ ] `send.py`: dry-run, Gmail drafts, approval, limits, gaps, `PAUSE`
9. [ ] `run.py`: runs every step, can resume after a crash
10. [ ] Tests with fake companies and no network, plus a 20-company hand check

**Done when** 20 real companies run in dry-run and, checked by hand: right website 20/20,
useful sentences 18+/20, true facts 20/20.

## Later
- Version 2: follow-ups, Reply Reader, Coach (needs about 50 sent mails)
- Version 3: LinkedIn post API, career-ops for job posts and CVs, daily schedule

## First prompt to paste in Claude Code
> Read CLAUDE.md and everything in docs/ and private/. Build Version 1 steps 1-5 in
> outreach/ with tests and sample data, in dry-run mode. Use placeholders for missing
> keys. Show me the test results at the end.
