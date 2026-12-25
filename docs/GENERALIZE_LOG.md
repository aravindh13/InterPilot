# Log of the "any user" work

Each cycle: what I believed, the one thing I did, what really happened.

## Phase 1: find what is author-specific (24 Dec 2026, no code changed)

**1. Names**
- Thought: earlier rounds removed the author's details, but some may be left in code or defaults.
- Action: searched all tracked files outside docs for the author's name, projects and earlier companies.
- Observation: one hit, "Wow Airlines", an invented company in a test. The problem is not names, it is hidden
  assumptions. So the rules themselves must be read and tried.

**2. Pitches of other trades**
- Thought: the checks on pitches were made with AI projects in mind.
- Action: ran 13 pitches of an invented web and data student through `pitch_problem`.
- Observation: 11 of 13 were refused. ASP.NET and Socket.io = "a link or email", 50k rows = "pay", "dashboard" and
  "website" = "names other work", "US farmers" = "us". 5 were refused for their verb. (G3, G4, G5, G18, G22)

**3. Company names that are normal words**
- Thought: the check "names another company" uses one main word, which can be a normal word.
- Action: 7 invented company names, one harmless AI line each.
- Observation: all 7 were a safety problem, for example "names another company: design". This was a surprise: it
  holds good mails, and it gets worse as the list of companies grows. (G2)

**4. Year of study**
- Thought: "5th semester, 3rd year" may confuse the year check.
- Action: 6 status texts against matching about-me lines.
- Observation: "5th semester, 3rd year" and "Year 3" were refused, the other 4 were fine. (G19)

**5. Cities**
- Thought: second names are known only for the author's region.
- Action: 14 addresses in 10 cities.
- Observation: 5 were found, 9 were not. Berlin works, so foreign addresses are not the problem, second names are. (G7)

**6. Signature**
- Thought: the "changed by hand" test looks at the shape of a name.
- Action: re-signed one waiting mail for 5 invented names.
- Observation: "Asha R." and a 6-word name were left alone as "by hand". The Tamil name worked. The test script
  itself crashed when it printed the Tamil name, so I checked that next. (G6)

**7. Tamil name in the terminal**
- Thought: our own commands may crash in the same way.
- Action: ran the terminal review with that name and piped output.
- Observation: UnicodeEncodeError. run.py and write.py already guard against it, approve.py and status.py do not. (G23)

**8. Private details in a project text**
- Thought: only the field code_only is kept from the AI.
- Action: put a phone number in a project description.
- Observation: it goes to the AI, Settings accepts it, and a pitch with it passes. (G1)

**9. Setup of a new person**
- Thought: Setup may count something as done too early.
- Action: made the default files in an empty folder and asked what is missing, with and without LM Studio.
- Observation: 7 steps missing, as it should be. With LM Studio and no model the AI step counts as done. (G11)

**10. Websites of other trades**
- Thought: the reader prefers startup words.
- Action: invented texts of a machine shop, a design studio and a data firm, with no field words.
- Observation: no sentence was picked and no "can pay" was found for any of them. With field words the sentences that
  hold one are picked, so the strategy hides part of this. (G14, G15)

**11. People and roles**
- Thought: roles and names on websites follow the author's field and simple English names.
- Action: 10 roles and 6 names.
- Observation: designers, analysts, supervisors and proprietors were not seen as roles. 5 of 6 names were not seen,
  among them "S Ramesh" and "K. Ramesh". (G16, G17)

**Not tried in Phase 1:** real AI answers for another field (G12, G13 are from reading the prompts), a real Google
Maps search in another city, macOS and Linux.

## Phase 3: the fixes (25 Dec 2026)

Written down after the work, from the commits and test runs. For every finding a test was written first and seen to
fail on the old code. For G23 and G27 that could not be shown alone, because their test file did not load on the old
code at all.

**12. Private details (G1, G24)**
- Thought: one place decides what the AI sees, so the number must be taken out there, not in each caller.
- Action: `personal.py` finds numbers, emails and address lines; `allowed_profile`, Settings and the pitches use it.
- Observation: the number is gone from the AI text, Settings refuses it, a pitch with it is refused.

**13. Names, cities, links and pay (G2 to G7)**
- Thought: normal words were treated as company names, project names, links or pay.
- Action: a single word counts only when it is written like a name, known technology names are not links, "k" is pay
  only next to a pay word, city names have second names.
- Observation: the design, web and data examples of Phase 1 pass, and the bad examples are still refused.

**14. Prompts and websites of other trades (G12 to G17)**
- Thought: examples in a prompt pull the answers to one field.
- Action: invented examples of other trades, more trade verbs, roles and name shapes.
- Observation: "yes" inside a customer's quote now counted as "this company can pay". Surprise, so I looked again:
  a sentence with quotation marks is skipped for this.

**15. Setup and Settings (G8, G9, G11, G18 to G22, G25)**
- Thought: a job can stand in for a project, and Setup must say which pitch is wrong and why.
- Action: the same status, verb and pitch checks for a job; the suggested fields are shown before they are saved.
- Observation: a person with only a job can finish Setup. LM Studio without a model is named as missing.

**16. Time zone (G10)**
- Thought: the sending window is in the user's zone, the Windows task runs on the computer's clock.
- Action: `TIME_ZONE` in Settings, the task start and its weekdays are converted.
- Observation: 3 old tests pinned "+05:30" in the task. They were changed, because that was the thing to fix. India
  stays the default and gets the same 9:40.

**17. The last small ones (G23, G26, G27)**
- Observation: a Tamil name no longer stops a terminal command. 1188 tests passed.

## Phase 4: the 8 invented users (25 Dec 2026)

**18. From an empty folder to the pipeline**
- Thought: if the fixes are complete, every user can get through Setup with the pages alone.
- Action: `tests/users.py` fills in the real Setup and Settings pages for each user, then runs the real pipeline with
  a fake AI, fake websites, fake DNS and a fake Gmail.
- Observation: the first save failed for all 8: my fake clock stood still, and two backups got the same name. Then all
  companies were held: my fake pages had under 100 words. Both were mistakes of the test, not of the app.

**19. Contacts that were lost**
- Thought: every invented contact is on a clear team page, so none may be held.
- Action: looked at the hold reason of each one.
- Observation: 5 of 17 people were not found. "Creative Director", "Data Analyst", "Principal Designer" and "Managing
  Partner" were read as names, "Dr." hid the first name, and "proprietor" did not match an owner. New findings G28,
  G29 and G30, fixed. A sixth (O'Brien) was a wrong address in my own data.

**20. The whole mail**
- Thought: checking for some words is weak. The test can build the expected mail from the fixture files.
- Action: compared every one of the 24 mails word for word, then approve 2, dry run, a reply that stops a follow-up,
  and a follow-up that is due during PAUSE.
- Observation: all 8 users pass. Two mistakes put in on purpose (wrong portfolio link, a reply that does not stop the
  follow-up) made the test fail, as they should.

**21. Bad input**
- Action: an empty resume, no status anywhere, a daily limit in the strategy, a phone number in a project.
- Observation: all four end with a clear reason and no changed file. My first check of the phone case failed and
  looked like a leak. It was not: the test asked for words that are never sent to the AI.

**22. Pages**
- Action: Setup, Settings and Review for the web developer and the designer, as tests and in a real browser.
- Observation: only their own data is shown. Review said "as the founder will read it", also for a Creative Director:
  the text is neutral now.
