# InternPilot

InternPilot helps a student ask companies for a **paid internship**. It finds companies in your
cities, reads their websites, and writes a short mail to each one that fits you. You read every
mail and press Approve. Only then can it go out, from your own Gmail.

It runs on your own **Windows** computer and opens in your browser. It works in **English only**: it
reads English websites and writes English mails.

![Home: one button starts the day](images/home.png)

*All names and companies in these pictures are invented.*

## What you need

- Windows 10 or 11, and [Python 3.11 or newer](https://www.python.org/downloads/).
  In the Python installer, tick **Add python.exe to PATH**.
- A Gmail account.
- An AI: a [Groq](https://console.groq.com) key (there is a free plan), an
  [Anthropic](https://console.anthropic.com) key (paid), or [LM Studio](https://lmstudio.ai) on
  your own computer (no key).
- Companies with a website in English, in any city or country. The kinds of company come from your
  own target fields. It is tested with 8 invented users (AI, web, mechanical, data, design and
  more), but real mails have so far gone to tech companies only.
- Your resume as a PDF, and a link to it that opens without a login.

## Set it up

1. Download this folder and double-click **`start.bat`**. The first start installs what it needs
   and takes a few minutes. Your browser then opens the Setup page.
2. Press **Make my files**, then do the steps on the page from top to bottom:

   | Step | What you do |
   |---|---|
   | AI key | choose the AI and paste its key |
   | Resume and profile | upload your PDF, tick what is right, fill in the rest |
   | Gmail | make a free Google client file (the page shows each click), then log in |
   | Target fields | let the AI suggest which kinds of company fit you, and change them |
   | Resume link | paste the link to your PDF |
   | Pitches | write one or two sentences about each project, in your own words |
   | Cities | say where to look |

3. Open **Settings, Sending**. The mode is `dry-run`: mails are only written to files, and nothing
   is sent. When you like what you see, type `review` there to allow real mails.

**No real mail can be sent until every step is done.**

![Setup](images/setup.png)

### The company finder (optional)

"Find companies" uses a separate free program,
[gosom/google-maps-scraper](https://github.com/gosom/google-maps-scraper). Download the Windows
file from its Releases page, name it `gmaps.exe`, and put it in a folder called `tools` here.

> **Please read this first.** Automated searches on Google Maps may be against Google's terms, and
> Google may block your connection for a while. InternPilot searches once a day, slowly, and stops
> when it sees a block, but the risk is yours.

Without it, put a search file (from google-maps-scraper, Outscraper or Apify) in
`private/searches/`. "Start my day" takes it in.

## Every day

1. Double-click `start.bat`.
2. Press **Find companies** if you want new ones (once a day).
3. Press **Start my day**. It reads replies, prepares follow-ups, scores companies and writes
   mails. It ends with "N mails ready to review".
4. Open **Review mails**. Each mail stands next to its proof. Press **A** to approve, **E** to edit
   or **R** to reject.
5. Approved mails go out in one of two ways:
   - **Auto-send** on Home: Windows sends them on weekdays at 9:40. Your computer must
     be on. The switch starts off.
   - by hand: `.venv\Scripts\python -m outreach.send`
6. When a company replies, answer it yourself in Gmail.

**Stop** ends the current job after the company it is on. **PAUSE** stops everything, sending too.

![Review: the mail and its proof](images/review.png)

## How it keeps you safe

These rules are in the code. No setting can change them.

- **You decide.** In `review` mode no mail goes out without your Approve. Any change to a mail
  takes the approval away.
- **Proof for every fact.** A fact about a company needs an exact quote and the page it came from.
  Without proof it is not in the mail.
- **Only true things about you.** Your pitches go in word for word, and they are checked against
  your profile.
- **The AI cannot send, and it cannot add links.** Code adds the resume, LinkedIn and GitHub links.
  There are never more than three.
- **Few mails.** At most 25 a day, with a slow start of 5, then 10, then 15. Only Monday to Friday,
  between 9:00 and 18:00 in your time zone (Settings, Sending; India by default).
- **Never twice.** One first mail per person and one follow-up. Nothing more after a reply or a no.
- **It stops by itself** when too many mails bounce, or when Gmail reports a problem.

Two more modes, `semi` and `auto`, approve mails by themselves. They can only be set by hand in
`.env`, and only work after 20 and 50 sent mails with few corrections.

![Settings: what you can change](images/settings.png)

## Your data

- Everything stays in this folder: your details in `private/`, your keys in `.env`, the database in
  `out/`. The dashboard opens on this computer only.
- The AI you choose gets the company's website text and the parts of your profile that mails may
  use. It never gets your name, email, phone, college or marks from the profile.
- When you upload a resume, the AI reads its text. Code first removes emails, phone numbers and
  address lines, but your name and college in that text are sent. With LM Studio nothing leaves your
  computer for the AI.
- The inbox login reads mail headers only, never the text of a mail.
- `private/`, `out/` and `.env` are not in git. To block a private file or key from being
  committed by mistake, run this once: `git config core.hooksPath .githooks`

## If something is wrong

| You see | Do this |
|---|---|
| "Python was not found" | install Python and tick "Add python.exe to PATH" |
| The Gmail login ends after 7 days | your Google app is in "Testing": publish it on the consent screen |
| "Find companies" says Google blocked it | wait until tomorrow |
| A mail is `stuck` | look in your Gmail Sent folder, then tell Home if it was sent or not |
| A wrong save in Settings | press "Undo last save" |

## For developers

```
.venv\Scripts\python -m pip install -e .[dev]
.venv\Scripts\python -m pytest
```

The tests use fakes. They never send a mail, call an AI or touch your files. Only
`outreach/send.py` can send.
