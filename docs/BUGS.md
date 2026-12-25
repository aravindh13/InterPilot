# Bugs found on 24 Dec 2026

A full bug hunt over `outreach/` and `outreach/dashboard/`. 35 entries: 0 critical, 7 high, 14 medium,
13 low, and 1 that works already (B2, it only gets a test). B36 (medium) and B37 (low) were found on 25 Dec 2026,
in the last check with 5 real companies. Fixed: 33 and the test for B2. Open for a decision: B10, B20 and B33.

No way was found to send a mail twice, to send without an approval, or to pass 25 a day.

"Proof": **run** = I made it happen in a temporary folder with fakes. **read** = I only saw it in the code.

### High

| Id | Area | What goes wrong | How to reproduce | Proof | Suggested fix | Status | Commit |
|---|---|---|---|---|---|---|---|
| B3 | Approve, edit | You can approve text you did not see. If the mail changes after the page opened (new signature, new link, another tab), A approves the new text. Saving an old edit form also overwrites newer text. | Open Review, change the mail in another tab, press A in the first tab. | run | The page and the CLI pass the hash of the text shown. A different text is refused: "it changed, look again". | fixed | `a7eccae` |
| B4 | Stuck mails | Some stuck mails can never be settled. After a crash just before the sent log is written, "It was sent" and "It was not sent" both fail. A mail still marked `sending` is shown as stuck, but both buttons refuse it. | Stop the program between the `sending` mark and the log line, then press either button. | run | `mark.resolve` adds the missing log line, and accepts `sending` when no send is running. | fixed | `7c99a79` |
| B5 | Resume upload | Saving a resume can hide unsent mails for ever. They go to `drafted`, which no screen shows. A changed GitHub link hits every mail that has "GitHub" in the signature. A changed degree hits every mail with the word "degree". A follow-up can never come back. Undo does not help. | Two approved mails, then save a changed GitHub link: both are `drafted` and the review list is empty. | run (Undo: read) | Links use the signature code instead. Follow-ups are left alone. Affected mails stay visible in Review with "write this again", and still cannot be approved. | fixed | `1e13887` |
| B6 | Approve | Checks are skipped when `strategy.yaml` or `profile.yaml` cannot be read. The dashboard then approves an old-version mail without the version and link checks. (`send.py` still stops.) | Break `strategy.yaml`, press A on an old mail: approved. | run | If the files cannot be read, approve is refused with the reason. | fixed | `a99ee23` |
| B7 | Refresh | If the window is closed or the power fails during a refresh, nothing is put back. The strategy is half new, and the pause "refresh running" stays. | End the program in the "scores" step. | run | At the next start, an unfinished refresh is put back from its copy, and you are told. | fixed | `fb33fdc` |
| B8 | Dashboard jobs | A job that fails very early never ends. With no `strategy.yaml`, or a broken `.env`, the page shows it running for ever. In the `.env` case `run.lock` stays too. | Press refresh with no `strategy.yaml`. | run | The whole job is inside one error handler: it always ends, says why and frees the lock. | fixed | `fb33fdc` |
| B9 | Gmail login | An expired login still shows "done", and the login button is hidden, so you cannot log in again from the dashboard. No internet at 9:40 is also reported as "no Gmail login". | Expired token file: Setup shows "done". Internet off: the message is about the login. | run (offline), read (button) | Always show "Log in again". Say "no internet" when that is the reason. | fixed | `e5f2bd1` |

### Medium

| Id | Area | What goes wrong | How to reproduce | Proof | Suggested fix | Status | Commit |
|---|---|---|---|---|---|---|---|
| B1 | Dashboard | When an edit is refused, your typed text is lost. A reject reason is lost too. | Save an edit without the "Subject:" line. | run | Show the refused text and reason again. | fixed | `a7eccae` |
| B10 | Sending | **Needs decision.** The bounce stop has no way out. With 5 mails sent, one bounce is 20%. You clear the pause and the next run pauses again, every time. "50 sent, no reply" is built the same way. | 5 sent, 1 bounce, clear the pause, send. | run (50 sent: read) | See "Your decisions". | needs decision | |
| B11 | Never-mention list | A phrase you add later is not checked in mails already written, so they can be approved and sent. An edited follow-up is not checked for that list or for added links. | Add a phrase that is in a waiting mail, press A. Type a link in a follow-up, save, approve. | run | Check the list and the links in approve and again just before sending, follow-ups too. | fixed | `f44772f` |
| B12 | Release | Release brings back the same held mail. The Writer's old answer comes from the cache: 0 new AI calls, same reason. The Scout's cache is built the same way. | Release a company the Writer held, run again. | run (Writer), read (Scout) | Release forgets the cached answers of that company. | fixed | `218d653` |
| B13 | Locks | After you close the window during a run, Start my day and all saves are refused for up to 3 hours. An empty lock file blocks for ever. | Leave a 10-minute-old `run.lock`, press Start my day. | run | The lock also stores the program's number. If that program is gone, the lock is free. | fixed | `3637e0d` |
| B14 | Dashboard | One bad line in `.env` breaks every page, PAUSE too. A `profile.yaml` saved in an old Windows encoding does the same. A scheduled send with a bad `.env` records nothing. | `DAILY_NEW_LIMIT=99` in `.env`, open any page: error 500. | run (scheduled send: read) | A plain page that names the bad line, PAUSE keeps working, and the send result is recorded. | fixed | `f337329` |
| B15 | Sending | Changes can collide with a send that is going. A resume-link change can set a mail that is being sent back to `passed`. Reject says "Rejected" for a mail that send already took; edit is built the same way. The sent log still blocks a second mail. | Change the link while a mail is `sending`. | run (edit: read) | Update only if the status and text are unchanged. If not, say so. | fixed | `e7ff4bb` |
| B16 | Refresh | The terminal commands (refresh, scout, write and others) do not take `run.lock`, so they can run beside the dashboard. A refresh also ignores a send that is going: if it fails, a mail just sent goes back to `sending`. | Fail a refresh while a mail is being sent. | run (send), read (locks) | These commands take `run.lock`. A refresh also takes `send.lock`. | fixed | `615a913` |
| B17 | Start my day | A search file that is open in Excel stops the whole day. | Keep the CSV open, press Start my day. | run | Note it, leave the file there and continue. | fixed | `e3cb1d6` |
| B18 | Inbox | A bounce is never found for a mail you marked "It was sent", because it has no thread. | Mark a stuck mail as sent, then read its bounce. | run | Match such mails by their address too. | fixed | `f7c1002` |
| B19 | Settings | If the mails cannot be updated after a save, you see error 500 although the setting was saved. | Lock the database during a Sending save. | run | Say "Saved, but the mails were not updated". The next Start my day updates the signature. | fixed | `d82bf8c` |
| B20 | Pitches | **Needs decision.** After you change a pitch or the about-me line, waiting and approved mails keep the old words, with no notice. | Change a question with an approved mail waiting. | run | See "Your decisions". | needs decision | |
| B21 | Settings | The words No, Yes, On and Off in a list are read back as true or false. | Save "No" as a skill. | run | Put quotes around these words when saving. | fixed | `d167038` |
| B22 | Reading sites | If two companies share a page address, the second one takes the saved page away from the first. | Two companies, one page URL. | read | Do not take over a page of another company. | fixed | `5f3b457` |
| B36 | Checker | Found in the last check. The Checker AI may add a line "hard_part: supported", which its answer form allows. Code called the answer broken, and a good mail was held. It happened to 1 of 5 real companies, never before. | A Checker answer with that extra line, twice. | run | Drop the line: the options already say it. "Not supported" there is still a contradiction. | fixed | `4b1225a` |

### Low

| Id | Area | What goes wrong | Proof | Suggested fix | Status | Commit |
|---|---|---|---|---|---|---|
| B23 | Dry-run | Skipped mails use up the daily limit in the outbox files. Reasons that would stop a follow-up are not named. | run (limit), read (reasons) | Count like a real run, and name the reasons. | fixed | `8aa3681` |
| B24 | Inbox | After "I answered", a second reply from the same company is never shown. | run | Show it again when a newer reply arrives. | fixed | `2fca2d1` |
| B25 | Dates | A reply between 00:00 and 05:30 shows the day before (UTC, not Indian time). | run | Show local time. | fixed | `37608f3` |
| B26 | Status | "Real sending is Phase 9" is old text. Follow-ups count as due when they are switched off. A task disabled in Windows is not shown as disabled. | run (follow-ups), read | Correct the three texts. | fixed | `3f11859` |
| B27 | Import | A CSV in an old Windows encoding ends the terminal command with a long error. | run | Say what is wrong in one line. | fixed | `ff9ccb2` |
| B28 | Mail text | "Dr. Asha Rao" gives "Hi Dr.,". | run | Leave titles out of the first name. | fixed | `2a6b83e` |
| B29 | Privacy | The scan does not look inside UTF-16 files. The log does not hide secrets inside lists. No real leak found. | run | Read UTF-16, and hide values in lists. | fixed | `c452322` |
| B30 | Windows | The "Start with Windows" file can fail if the folder path has letters outside English. | read | Write the file so that such paths work. | fixed | `39ef4c0` |
| B31 | start.bat | After an update that needs new packages, they are not installed. | read | Install again when `pyproject.toml` changed. | fixed | `ec1c3f7` |
| B32 | AI | LM Studio's "too many requests" text says "Groq". Stop can take about a minute while it waits for Groq. | read | Use the right name, and check Stop while waiting. | fixed | `43d555d` |
| B33 | Follow-ups | **Needs decision.** Public holidays count as working days, for sending and for follow-ups. | run | See "Your decisions". | needs decision | |
| B34 | Code | pyflakes gives 6 warnings: 2 imports kept on purpose, 4 leftovers in tests. | run | Clean them up. | fixed | `3adafc4` |
| B35 | Marks | "It was not sent" puts a mail back in Review even if the company already replied. Send still refuses it. | run | Cancel it instead. | fixed | `7c99a79` |
| B37 | Status | Found in the last check. A follow-up that you approved is still counted as "waits for you". | run | Count only the ones not approved yet. | fixed | `6889cea` |

### Not a bug

| Id | Area | Result | Status | Commit |
|---|---|---|---|---|
| B2 | Follow-ups and PAUSE | **Works already.** I made one due during PAUSE: it stayed approved, went out once after the pause ended, and never a second time. I will add a test so it stays that way. | fixed | `f7c1002` |

## Decisions still needed


These three change a rule or cost AI tokens, so they are not fixed until Aravind decides.

1. **B10, bounces.** Suggestion: when you clear the pause yourself, sending continues until the next new bounce. The 5% rule stays.
2. **B20, changed pitch.** Suggestion: mark those mails as old, so that you must press "Write this mail again". This costs AI tokens.
3. **B33, holidays.** Suggestion: a small list of dates in Settings on which nothing is sent and which do not count as working days.
