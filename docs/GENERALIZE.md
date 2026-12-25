# What still assumes one kind of user (Phase 1, 24 Dec 2026)

The fixes started on 25 Dec 2026, after a yes. The table "Status" at the end shows what is done.

Proof: **run** = shown with invented users in a small test. **read** = only seen in the code.
Severity: **high** = a user is stopped, a private detail leaks, or good mails are held.
**medium** = worse results or a confusing step. **low** = small.

## Findings

### High

| Id | Where | Why it breaks other users | Proof | Fix |
|---|---|---|---|---|
| G1 | strategy.py:153 `allowed_profile`, settings_edit.py:241 `check_profile`, pitches.py:125 | A phone number or email written inside a project description goes to the AI, is accepted by Settings, and a pitch with that phone number passes every check. | run | Refuse it in Settings with a clear message, take it out in `allowed_profile`, and refuse it in a pitch. |
| G2 | check.py:354 (`other_companies`) | One company called "Design Tree Studio" in the list makes every AI line with the word "design" a safety problem, so those mails are held. The same happens with website, creative, precision, motion, mobile and insight. Worst for design, web and mechanical students. | run | Always look for the full company name. Look for a single word only when it is written like a name (capital letter inside a sentence). |
| G3 | pitches.py:43 and :79 (`other_work_words`) | With projects "Weather Dashboard" and "Portfolio Website", the pitch of a third project may not use the words "dashboard" or "website". The ignore list holds AI words only (agent, model, adaptive). | run | A word counts only if it is a real name word: skip normal product words of every field. |
| G4 | check.py:122 `_LINK` | "ASP.NET" and "Socket.io" are read as links, so a web developer's pitch is refused and an AI line about them is a safety problem. | run | Allow known technology names. Real addresses are still refused. |
| G5 | check.py:125 `_PAY` | "50k rows", "10k orders" and "4K video" are read as pay: a data analyst's pitch is refused. Pay in euro, pound, "lakhs" or "rupees 5000" is not seen at all. | run | "k" is pay only next to a pay word or a currency. Add the missing currencies. |
| G6 | approve.py:345 `resign` | A name that ends with an initial ("Asha R.") or has more than 5 words is taken for a sentence. A new signature or link never reaches that user's waiting mails. | run | Compare the block with the signature that code wrote, not with the shape of a name. |
| G7 | clean.py:20 `CITY_ALIASES` | Other names are known for 4 cities only. Gurgaon is not Gurugram, Bombay is not Mumbai, New Delhi is not Delhi, Mysore is not Mysuru, Cochin is not Kochi, Munich is not München. Those companies are dropped for ever unless remote. | run | Add the common second names of large cities, and let the user write their own in Settings ("Pune = Pimpri-Chinchwad"). |

### Medium

| Id | Where | Why it breaks other users | Proof | Fix |
|---|---|---|---|---|
| G8 | write.py:279 `SIGN_LINKS`, resume.py:28 `LINK_NAMES`, settings_edit.py:39 `BASICS` | A design student has a portfolio, not GitHub. There is no place for it: it is refused from the resume, missing in Settings and never in the signature. | run | Add a portfolio link. See decision 1 for the limit of 3. |
| G9 | strategy.py:33 `Support.projects`, setup_check.py:34 | A student with only a job or internship and no project cannot finish Setup and cannot have a target field. | read | See decision 2. |
| G10 | log.py:12 `LOCAL`, send.py:72, autosend.py:67 | The time zone is always the one of the computer. It cannot be chosen or seen in Setup. | read | A time zone setting in Setup, IST by default, used for the window, dates and follow-ups. The Auto-send task gets its start time converted. Setup warns if the computer uses another zone. |
| G11 | setup_check.py:43 | With LM Studio and no model chosen, the AI step counts as done. The first run then fails. | run | Ask for the model id, and check that LM Studio answers when the user saves. |
| G12 | scout.py:53 `SYSTEM` | Both examples in the scoring prompt use the field `ai_agents`. A small model copies examples, and that id does not exist for other users. | read | One example from another trade, with ids that are clearly placeholders. |
| G13 | write.py:93, samples/1.txt to 3.txt | The example topic is "multilingual voice agents". All 3 sample mails are from a Computer Science student (AI, data, web), and every user without own samples gets their tone from them. | read | Samples from different trades (mechanical, design, data), and a neutral topic example. |
| G14 | read.py:478 `_DOES`, read.py:486 `GENERAL_KEYWORDS` | The words that pick good sentences are startup words (platform, api, saas, "series a"). "We manufacture hydraulic cylinders", "We analyse footfall for 120 shops" and "Kite Studio crafts brand identities" score 0 unless a field word is in them. | run | Add everyday doing words: manufacture, supply, craft, research, analyse, test, train. |
| G15 | read.py:571 `_PAY` | "Can pay" is seen only from startup words (raised, funding, "our clients include"). "We have supplied 40 OEMs since 1998" and "Clients: ..." are not seen, so normal firms get fewer points and are held more often. | run | Add plain customer and supplier wording, still with the exact sentence as proof. |
| G16 | contact.py:53 `_ROLE_WORDS`, contact.py:226 `_tokens` | "Senior Designer", "Principal Designer", "Data Analyst", "Workshop Supervisor" and "Proprietor" are not seen as roles. A Creative Director does not fit "design lead". The person is missed. | run | Add role words of other trades. Proprietor and managing partner count as founder. |
| G17 | contact.py:52 `_NAME` | "S Ramesh", "K. Ramesh", "A. P. Kumar", "Zoë Müller" and "O'Brien Lee" are not seen as names, so the mail says "Hi Company team". Names with an initial are the normal form in South India. | run | Allow initials and accents. The address must still match the name. |
| G18 | check.py:152 `_WE` | "US" (the country) is read as "us": "US clients" is a safety problem in a pitch and in an AI line. | run | Capital "US" is the country. |
| G19 | pitches.py:118 `_ordinal` | "5th semester, 3rd year" is read as year 5, so a true "third-year" is refused, and that holds every mail. "Year 3" is not understood. | run | Read the number next to the word "year". |
| G20 | dashboard/settings_pages.py `first_fields`, setup.html:39 | "Suggest my fields" saves the AI's strategy at once. The user never approves it. | read | Show it first and save after a yes, as the terminal command does. |
| G21 | setup_check.py:66 | If no pitch can be used, Setup only says "no project has a pitch that can be used". It does not say which project or why (no status, no pitch, wrong verb). | read | Name each project with its reason. |

### Low

| Id | Where | Why it breaks other users | Proof | Fix |
|---|---|---|---|---|
| G22 | check.py:108 `_DONE`, `_DOING` | "I fabricated", "I programmed", "I coded", "I trained" and "I analysed" are refused for a finished project. "I built" always works. | run | Add these verbs to finished and to in development. |
| G23 | approve.py:384 `review`, status.py | A Tamil name stops the terminal review with an error when the output is not a real console window. The dashboard is fine. | run | The same one line that run.py and write.py already have. |
| G24 | resume.py:105 `_phones` | A phone number with fewer than 10 digits (for example 9123 4567 in Singapore) is not removed from the resume text the AI gets. | run | In the top lines of a resume, 7 digits or more are a phone. |
| G25 | setup_check.py:46 | Setup is complete without the login that reads replies. Then no follow-up is ever made. | read | Show it as a separate line: "optional, but no follow-ups without it". |
| G26 | privacy.py:24, .gitignore:3 | Two folder names from the author's own computer are fixed there. Harmless. | read | Keep in .gitignore, note why. |
| G27 | README.md:26 | It says that it "has mostly been tried with tech companies". True today. | read | Change it after Phase 4, to what was really tested. |
| G28 | contact.py `_name_like` | Found with the test users. A role of two capital words ("Creative Director", "Data Analyst", "Managing Partner") was read as a second person's name, so the page looked unclear and the contact was lost. | run | A line that starts or ends with a role word is not a name. |
| G29 | contact.py `_local_matches` | Found with the test users. "Dr. Anil Joshi" with anil@ did not match because of the title, "S. Asha Rao" with asha@ because of the initial. | run | Leave the title out, and compare every full name. |
| G30 | contact.py `role_fits` | Found with the test users. A user who wants "proprietor" got no owner and no managing partner. | run | Every word for the owner means the owner. |

## Decisions

1. **Portfolio link (G8).** The rule is 3 links: resume, LinkedIn, GitHub. Suggestion: the rule stays at 3. The
   user has one more place that can be a portfolio **or** GitHub. For a design student it is the portfolio.
2. **No project, only a job (G9).** Suggestion: a job with facts and a status can stand for a project, in the
   fields and in Setup. The same proof checks count.
3. **Windows and English.** Double-click start, Auto-send and Notepad are for Windows only, and mails, prompts and
   website reading are in English only. Suggestion: keep both as limits and say so clearly in Setup and README.

## Checked and already fine

- No name, project, pay figure, Gmail address, phone or link of the author in the code, prompts, templates, samples
  or default files (search and the privacy scan). Only docs/, CLAUDE.md and PLAN.md name the author, and the public
  copy leaves them out.
- The default files of a new user are empty (TODO), and Setup names 7 missing steps.
- A strategy that sets a daily limit is refused, also inside a field and with an invented key.
- Search words, website words and contact roles come from the user's own fields. The Google search uses their cities.
- Missing links are left out of the signature. A Tamil name is right in the signature and in the follow-up.
- Each agent can have its own AI. A missing key is named in Setup.

## Overlap with docs/BUGS.md

These open bugs also hit other users and are fixed there: B9 (log in again), B12 (release), B14 (one bad line in
`.env`), B21 (No and Yes in a list), B28 ("Hi Dr.,").

## Status

| Id | Status | Commit |
|---|---|---|
| G1 | fixed | `963ba2c` |
| G24 | fixed | `963ba2c` |
| G7 | fixed | `33d4987` |
| G6 | fixed | `e82abe3` |
| G2 | fixed | `4715a62` |
| G3 | fixed | `4715a62` |
| G4 | fixed | `4715a62` |
| G5 | fixed | `4715a62` |
| G12 | fixed | `4fbd1a2` |
| G13 | fixed | `4fbd1a2` |
| G14 | fixed | `640a9e0` |
| G15 | fixed | `640a9e0` |
| G16 | fixed | `49664b5` |
| G17 | fixed | `49664b5` |
| G18 | fixed | `362a8c1` |
| G19 | fixed | `362a8c1` |
| G22 | fixed | `362a8c1` |
| G8 | fixed | `3d63c76` |
| G9 | fixed | `0577a11` |
| G11 | fixed | `d9d6dda` |
| G21 | fixed | `d9d6dda` |
| G20 | fixed | `e99cf90` |
| G25 | fixed | `e99cf90` |
| G10 | fixed | `081a64a` |
| G23 | fixed | `678616d` |
| G26 | fixed | `0961a80` |
| G27 | fixed | `8658a60` |
| G28 | fixed | `daca941` |
| G29 | fixed | `daca941` |
| G30 | fixed | `daca941` |
