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
