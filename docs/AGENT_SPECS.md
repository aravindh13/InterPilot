# Agent specs

All output is validated with Pydantic. Bad JSON: retry once, then hold.
Code counts words, characters and limits, not AI. The models below are not run yet.

| Agent | Version | Model | Gets | Must not get |
|---|---|---|---|---|
| Strategy | 1 (Phase 4, `strategy --suggest`) | strong (`STRATEGY_MODEL`) | `strategy.allowed_profile(profile)` (an allow-list) and the current field ids | `code_only`, `target_not_achieved`, anything off the allow-list, any website text |
| Scout | 1 | small | 5-8 sentences, scoring rules, skills, the fields from `strategy.yaml` (fixed prompt part) | full resume |
| Writer | 4 (Phase 6) | `WRITER_MODEL`, low effort | first name and role, company, verified facts with quotes, my pitch and about_me (fixed text, so it does not repeat them), Scout's hints (not proof), samples (tone only) | whole website, any email or phone, last name, the profile, `code_only`, `private_note`, `target_not_achieved` |
| Checker | 4 (Phase 6) | `CHECKER_MODEL`, low effort | the 4 parts, `fact_used`, facts with quotes, my pitch | Writer's prompt or reasoning; the profile; it is never told an AI wrote the mail |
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
    subject: str                     # max 60 characters, about their product or problem
    opener: str                      # one sentence about one specific fact
    bridge: str                      # one sentence: why their problem is close to my pitch
    note_line: str                   # one sentence about them, for the LinkedIn note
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
    subject: str
    opener: str
    bridge: str
    note_line: str
    fact_used: str
    facts: list[Fact]
    my_pitch: str
    second_look: str | None = None   # set when its last answer contradicted itself


class Mark(BaseModel):
    score: int = Field(ge=0, le=2)
    reason: str | None = None        # required for any score below 2 (checked in code)


class Scores(BaseModel):
    """Checker's marks, 0 (bad) to 2 (good). Any 0, or a total below 6, means fix (in code)."""
    specific: Mark                   # opener is about THIS company
    subject: Mark                    # subject is about their product or problem
    bridge: Mark                     # a clear, believable reason their problem is close to mine
    natural_english: Mark            # a friendly student, not a brochure


class PartCheck(BaseModel):
    part: Literal["subject", "opener", "bridge", "note_line"]
    status: Literal["supported", "not_supported"]
    proof: str | None = None         # opener, note_line: exact words from a fact quote
    reason: str | None = None        # required when not_supported (checked in code)


class CheckerOutput(BaseModel):
    id: int
    result: Literal["pass", "fix", "hold"]
    scores: Scores
    parts: list[PartCheck]           # each of the 4 parts exactly once (checked in code)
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


def final_result(out: CheckerOutput, tries: int) -> str:
    bad = any(c.status == "not_supported" for c in out.claims) or bool(out.missing_claims)
    if out.result == "hold":
        return "hold"
    if bad or out.result == "fix":
        return "fix" if tries == 0 else "hold"
    return "pass"
```
**Fixed pitch (Phase 6, `private/pitches.yaml`, `outreach/pitches.py`).** Everything about
Aravind in a mail is fixed text he approved: the pitch for one project or job, `about_me`
and a question (chosen by company id). The AI writes only `subject`, `opener`, `bridge`,
`note_line` and `fact_used`. A pitch is used only if it matches its status and facts in
`profile.yaml` (right verb, says "in development", no live or built claim, numbers from the
profile, no other work); a TODO pitch is never used.

Code checks on the company part before Checker (`check.code_problems`, 0 tokens;
SYSTEM_DESIGN.md 3.14). Before any check, special dashes, hyphens, spaces and quotes become
plain ones (`check.norm`). Subject: at most 60 characters, "paid" or "intern", a word from a
fact or the company name, never my project's name. Opener, bridge, note_line: one sentence
each; the opener starts "Your site says" / "I read that" and has at most 25 words, the bridge
at most 25. `fact_used` is a real fact. The LinkedIn note (note_line + the fixed tail) is under
200 characters. The main text code builds (greeting to question) is 50 to 100 words and names
the company. On the AI's parts only: no placeholder, link or email; "we" / "our" / "us" only
inside a question; numbers only from fact quotes or the fixed texts; no other company or
other work; no "v1", pay, promise or cliché; no 8-word run from a sample; no 6-word run from
my pitch, about_me or question; no 8-word run from a fact quote (12 allowed in an opener that
starts like "Your site says"). A code failure uses up the one allowed fix (the Checker is
skipped for that draft).

Checker checks only the 4 parts: the opener must be supported by `fact_used` with an exact
proof, the note_line by a fact, the bridge must link their problem to my pitch with no new
facts, the subject must be about their product or problem. It asks of each sentence "Who is
speaking, and is this true for that person?", and scores 0-2: specific, subject, bridge,
natural English, with a reason for every score below 2 and every part not supported. Code
(`check.judge`) treats a proof that is not an exact piece of the quote as not supported,
turns any 0 or a total below 6 into "fix", and never passes a listed problem. A broken
answer (`check.broken`: not supported with no reason, pass with an unsupported part, full
scores with nothing supported, "fix" with nothing wrong, missing parts) is asked once more
and does not use up the fix; broken twice holds the mail.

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
