# Agent specs

All output is validated with Pydantic. Bad JSON: retry once, then hold.
Code counts words, characters and limits, not AI. The models below are not run yet.

| Agent | Version | Model | Gets | Must not get |
|---|---|---|---|---|
| Strategy | 1 (Phase 4, `strategy --suggest`) | strong (`STRATEGY_MODEL`) | `strategy.allowed_profile(profile)` (an allow-list) and the current field ids | `code_only`, `target_not_achieved`, anything off the allow-list, any website text |
| Scout | 1 | small | 5-8 sentences, scoring rules, skills, the fields from `strategy.yaml` (fixed prompt part) | full resume |
| Writer | 4 (Phase 6) | `WRITER_MODEL`, low effort | first name and role, company, verified facts with quotes, my pitch and about_me (fixed text, so it does not repeat them), Scout's hints (not proof), samples (tone only), two invented examples (topic, opener, 3 hard_part options) | whole website, any email or phone, last name, the profile, `code_only`, `private_note`, `target_not_achieved` |
| Checker | 4 (Phase 6) | `CHECKER_MODEL`, low effort | the topic, the opener, the hard_part options that passed code, `fact_used`, the opener's new words, facts with quotes | Writer's prompt or reasoning; the profile; it is never told an AI wrote the mail |
| Reply Reader | 2 | small | our mail, their reply | other companies |
| Coach | 2 | strong | results table | full mails |

## Before Scout (code)
1. **Finder:** company name must appear on the site, city must match, and it must be the
   company's own website (not LinkedIn, Justdial or Facebook).
2. **Page Reader:** home, about, careers. Needs 100+ words, no error, parked or
   "verify you are human" page. Save the read date; re-read after 30 days.
3. **Sentence Picker:** exact copies with URLs, 30-300 characters, scored by general
   keywords in code (hiring, intern, funding, customers ...) plus the `website_keywords`
   of every field in `private/strategy.yaml`.
   Skip reviews. At least one sentence must say what the company does, else review list.

## Models
```python
from typing import Literal
from pydantic import BaseModel, Field


class Sentence(BaseModel):
    text: str
    url: str


class ProjectLine(BaseModel):
    name: str
    line: str        # one line from profile.yaml; experience lines carry their status


class FieldBrief(BaseModel):
    id: str
    name: str
    strong_match: str
    keywords: list[str]


class ScoutCompany(BaseModel):
    id: int
    company: str
    sentences: list[Sentence]


class ScoutInput(BaseModel):          # one call: Aravind's side, then up to 5 companies
    my_skills: list[str]
    my_projects: list[ProjectLine]
    fields: list[FieldBrief]
    companies: list[ScoutCompany] = Field(min_length=1, max_length=5)


class Fact(BaseModel):
    text: str
    quote: str = Field(min_length=20)
    url: str


class ScoutOutput(BaseModel):
    id: int
    what_they_do: str
    field_fit: int = Field(ge=0, le=3)    # fit with the best strategy.yaml field
    best_field: str | None = None         # field id; checked in code (strategy.valid_field)
    match: int = Field(ge=0, le=2)
    match_reason: str
    best_project: str | None = None
    facts: list[Fact] = Field(default_factory=list, max_length=3)
    unsure: bool


class ScoutBatchOutput(BaseModel):
    results: list[ScoutOutput]        # each id exactly once; checked in code


class Person(BaseModel):
    first_name: str | None = None   # never the last name, never the email
    role: str | None = None


class Project(BaseModel):
    """The ONE project or job the mail is about. `pitch` is fixed text Aravind approved
    (private/pitches.yaml); the AI never writes or changes it."""
    name: str
    status: str
    verb: str                        # "I built" | "I'm building" | "I designed" | "I work on" |
    #                                  "I worked on"
    pitch: str


class Hints(BaseModel):
    """Scout's guesses: hints for the angle, never proof, never stated as facts."""
    what_they_do: str
    match_reason: str


class WriterOutput(BaseModel):
    """Only the company part. Code builds the rest of the mail around it (SYSTEM_DESIGN 3.14)."""
    topic: str                       # 2 to 6 words about their product; code builds the subject
    opener: str                      # one sentence about one specific fact
    hard_part_options: list[str] = Field(min_length=3, max_length=3)   # 3 different sentences:
    #   a specific difficulty in THEIR product, as an opinion; never about me. Code drops the
    #   ones that break a rule and the Checker picks the most specific.
    fact_used: Literal["fact_1", "fact_2", "fact_3"]


class WriterInput(BaseModel):
    id: int
    company: str
    person: Person
    facts: list[Fact] = Field(min_length=1)   # fact_1, fact_2, ... in this order
    my_pitch: str                    # fixed text about me; the AI must not repeat it
    about_me: str                    # fixed text; the AI must not repeat it
    hints: Hints
    fix_notes: str | None = None
    previous_draft: WriterOutput | None = None


class CheckerInput(BaseModel):
    id: int
    topic: str
    opener: str
    options: dict[str, str]          # option_1.. : the hard_part lines that passed the code checks
    fact_used: str
    facts: list[Fact]
    new_words: list[str]             # opener words that are not in the fact_used quote (code)
    second_look: str | None = None   # set when its last answer contradicted itself


class Mark(BaseModel):
    score: int = Field(ge=0, le=2)
    reason: str | None = None        # required for any score below 2 (checked in code)


class Scores(BaseModel):
    """Checker's marks, 0 (bad) to 2 (good). Any 0, or a total below 6, means fix (in code)."""
    specific: Mark                   # opener is about THIS company
    topic: Mark                      # the topic is true and specific to their product
    hard_part: Mark                  # names a specific difficulty someone building it knows
    natural_english: Mark            # a friendly student, not a brochure


class PartCheck(BaseModel):
    part: Literal["topic", "opener", "hard_part"]
    status: Literal["supported", "not_supported"]
    proof: str | None = None         # exact words from a fact quote (opener: the fact used)
    reason: str | None = None        # required when not_supported (checked in code)


class OptionCheck(BaseModel):
    option: str                      # one of CheckerInput.options
    status: Literal["supported", "not_supported"]   # every product or feature it names is in a fact
    proof: str | None = None         # exact words from a fact quote for what it names
    reason: str | None = None        # required when not_supported (checked in code)


class WordCheck(BaseModel):
    word: str                        # one of CheckerInput.new_words
    verdict: Literal["accept", "reject"]
    reason: str | None = None        # required for reject (checked in code)


class CheckerOutput(BaseModel):
    id: int
    result: Literal["pass", "fix", "hold"]
    scores: Scores
    parts: list[PartCheck]           # topic and opener, once each (checked in code)
    options: list[OptionCheck] = Field(default_factory=list)   # one entry for every option shown
    picked: str | None = None        # "option_2": the most specific TRUE option; null if none is true
    picked_why: str | None = None    # why that one (required when picked, checked in code)
    new_words: list[WordCheck] = Field(default_factory=list)   # a verdict for every listed word
    problems: list[str] = Field(default_factory=list)
    fix_notes: str | None = None


class ReplyOutput(BaseModel):
    type: Literal["interested", "question", "not_now", "no"]
    needs: str
    draft_reply: str
    urgent: bool


class CoachOutput(BaseModel):
    finding: str
    confidence: Literal["low", "medium", "high"]
    change_to_test: str
```

## Safety checks in code
```python
def clean(text: str) -> str:
    return " ".join(text.lower().split())


def fact_is_real(fact: Fact, sentences: list[Sentence]) -> bool:
    quote = clean(fact.quote)
    return len(quote) >= 20 and any(
        fact.url == s.url and quote in clean(s.text) for s in sentences
    )
```
**Fixed pitch (Phase 6, `private/pitches.yaml`, `outreach/pitches.py`).** Everything about
Aravind in a mail is fixed text he approved: the pitch for one project or job, `about_me`
and a question (chosen by company id). The AI writes only `topic`, `opener`, three
`hard_part_options` and `fact_used`. Code builds the subject ("Paid intern for <topic>") and
the LinkedIn note. A pitch is used only if it matches its status and facts in `profile.yaml`
(right verb, says "in development", no live or built claim, numbers from the profile, no
other work); a TODO pitch is never used.

**The hard_part line** replaces the old "bridge". It is ONE sentence, at most 22 words, that
names a specific difficulty in THEIR product that someone building it would recognise. It is
an opinion ("sounds like", "I imagine", "must be"), and it never mentions Aravind, his project
or his work. Any product or feature it names must be in one of the company's facts. The Writer
returns 3 different options in the same call. Code drops every option that breaks a safety
rule; the Checker says which of the rest are true (an exact proof from a fact quote for what
each one names) and picks the most specific true one. If the pick is not true after code
checks its proof, code takes the next true option before the one fix is used. If none is
true, the draft uses the one fix.

**Topic and subject.** The Writer returns only `topic`, 2 to 6 words about their product
(for example "multilingual voice agents"), with no "paid" or "intern". Code builds the subject
"Paid intern for <topic>" (at most 60 characters). The Checker checks only that the topic is
true and specific, with an exact proof from any fact quote that is about the topic.

**LinkedIn note (built by code).** "I read about <company>. <hard_part> I'm looking for a paid
internship. Could we connect?" If it is 200 characters or more, the first sentence is left out.
If it is still too long, the shortest true hard_part option is used. If even that is too long,
the note is only "I'm looking for a paid internship. Could we connect?" and the mail carries a
warning. There is no `note_line`.

**Opener.** Supported when its meaning matches the `fact_used` quote with nothing added. It does
not need the same words. Only the Checker's proof must be an exact piece of that quote. The
Checker must never ask the Writer to copy the quote: its prompt says so, and code drops every
sentence of its reasons and fix notes that does (`check.calm`).

**Only code holds; the Checker warns (`checker-7`).** The Checker judges for hard_part only the
products, features, numbers and customers an option names: a difficulty (accuracy, speed,
accents, scale) is an opinion, not a claim. Plain verbs (provide, offer, enable, ...) are never
a rejected new word. Code safety rules hold the mail after the one fix: a number that is not
in a quote, a vague number, the wrong speaker
("we", "our", "us"), the wrong project status ("I built" in the AI's text, a promise), another
company's name or other work of mine, private data ("v1"), pay, a link or email, a placeholder,
text copied from a sample, an option that talks about me or my project. Everything the
Checker doubts (a topic, opener or option it could not prove with an exact quote, a rejected
new word, a Checker "fix" or "hold") or scores low (any 0, or a total below 6), and style
problems (a pasted quote, a cliché, an awkward or too long or too short line, no opinion
word, a repeated hard_part, a repeated pitch), use the one fix; if one is still there after
it, the mail is `passed` with a **warning** (`mails.warnings`, a JSON list, RED first):
"RED: ..." for a doubt about truth, "yellow: ..." for style. The preview and the approval
screen show every warning. In `semi` and `auto` mode a mail with any warning does not become
`approved` by itself: it waits for Aravind. No Checker answer, or one that is broken twice,
holds the mail.

Code checks on the company part before the Checker (`check.screen`, 0 tokens;
SYSTEM_DESIGN.md 3.14). Before any check, special dashes, hyphens, spaces and quotes become
plain ones (`check.norm`). Topic: 2 to 6 words, never my project's name or short name. Opener:
one sentence; it starts "Your site says" / "I read that" and has at most 25 words.
`fact_used` is a real fact. The main text code builds (greeting to question), with each
option, is 50 to 100 words and names the company. On the AI's text only (topic, opener and
every option): no placeholder, link or email; "we" / "our" / "us" only inside a question;
numbers only from fact quotes or the fixed texts, and exact (a vague "hundreds", "thousands",
"dozens" is refused); no other company or other work; no "v1", pay or promise; no 8-word run
from a sample; no cliché; no 6-word run from my pitch, about_me or question.

- **Fact copying.** An opener that starts like "Your site says" already credits them, so a
  list from the quote is allowed; pasting the whole quote (a run of 90% of its words) is a
  style problem. A topic or hard_part option: 7 words in a row from a fact at most.
- **Opener new words.** Code lists the opener words that are not in the `fact_used` quote
  (`check.new_words`: grammar words, the intro and the company name are skipped; "agent" and
  "agents" count as the same word). The Checker must accept or reject each one: a word that
  adds a detail, kind, size, quality or claim ("custom", "hundreds") is rejected, and one
  rejected word makes the opener not supported (a truth problem).
- **hard_part options.** One sentence; at most 22 words; an opinion word; no "I", "my" or
  "me" (except "I imagine", "I'd guess" and the like); no project name; it must not start with
  "Building" or "Creating"; never "feels close", "feels similar" or "close to my". It must
  not share 5 words in a row with the hard_part of any earlier mail or preview (also the old
  "bridge" lines), with another option of the same call, or with an example in the Writer's
  prompt; common openers such as "sounds like the hard part" are left out of that compare.
- A code failure in the first round (any problem, safety or style) uses up the one allowed fix;
  the Checker is skipped for that draft. In the round after the fix, a safety problem holds
  the mail, and everything else is kept as a warning (RED for truth, yellow for style).

Checker checks the topic, the opener and the hard_part options: the topic and the opener must
be supported by a fact with an exact proof; each option is supported only if every product,
feature or number it names is in a fact quote (exact proof). It asks of each sentence "Who is
speaking, and is this true for that person?", picks one supported option (`picked`, with
`picked_why`; null when none is supported), gives a verdict for every new word, and scores
0-2: specific, topic, hard_part, natural English, with a reason for every score below 2 and
every part or option not supported. It does not see my pitch or the profile. Code
(`check.judge`) treats a proof that is not an exact piece of a quote, or that is about something
else than the text it supports (`check.relevant`: a proof about "250+ enterprises" cannot back
"real-time transcription"), as not supported; takes the next true option if the Checker's pick
fails; treats a rejected new word as the opener not supported; and turns any 0 or a total below
6 into a style problem. A broken answer (`check.broken`: not supported with no reason, pass
with an unsupported part, no true option or a rejected word, full scores with nothing
supported, "fix" with nothing wrong, missing parts or options, a pick that is not a supported
option or has no reason, a supported option with no pick, a new word with no verdict) is asked
once more and does not use up the fix; broken twice holds the mail.

**Strategy (`private/strategy.yaml`, `outreach/strategy.py`).** 1-3 target fields made
from Aravind's profile. Each field names its company types, search words, website
keywords, strong match, contact roles, best projects, mail angle, demo offer and resume
link, plus the profile skills and projects that support it. Code refuses a field with no
supporting skill or no described project, and refuses any file that tries to set a safety
rule. In Phase 4 an AI step writes it from `allowed_profile` and the same checks apply.
Scout's `best_field` and Writer's `cv_version` must be a field id from this file.

**Samples guide tone only.** Writer copies the length and voice of the sample mails,
never their content: every claim comes from verified facts or the profile.
Reply Reader only drafts. Coach changes one thing at a time, about 50 mails per version.
