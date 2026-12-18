# Agent specs

All output is validated with Pydantic. Bad JSON: retry once, then hold.
Code counts words, characters and limits, not AI. The models below are not run yet.

| Agent | Version | Model | Gets | Must not get |
|---|---|---|---|---|
| Strategy | 1 (Phase 4, `strategy --suggest`) | strong (`STRATEGY_MODEL`) | `strategy.allowed_profile(profile)` (an allow-list) and the current field ids | `code_only`, `target_not_achieved`, anything off the allow-list, any website text |
| Scout | 1 | small | 5-8 sentences, scoring rules, skills, the fields from `strategy.yaml` (fixed prompt part) | full resume |
| Writer | 1 (Phase 6) | strong (`WRITER_MODEL`) | contact's first name and role, company, verified facts with quotes, ONE project or job with its status and verb, degree and year, goal, mail angle, demo offer, Scout's hints (not proof), samples (tone only) | whole website, any email or phone, last name, `code_only`, `private_note`, `target_not_achieved`, any field off the allow-list |
| Checker | 1 (Phase 6) | small (`CHECKER_MODEL`) | mail, claims list, facts with quotes, the project and its status, `allowed_profile` | Writer's prompt or reasoning; it is never told an AI wrote the mail |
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
    """The ONE project or job the mail talks about, with its status and the verb it allows."""
    name: str
    details: str
    status: str
    verb: str                        # "I built" | "I'm building" | "I designed" | "I work on"
    result: str | None = None


class AboutMe(BaseModel):
    degree: str | None = None
    year: str | None = None


class Hints(BaseModel):
    """Scout's guesses: hints for the angle, never proof, never stated as facts."""
    what_they_do: str
    match_reason: str


class Draft(BaseModel):
    subject: str
    body: str
    linkedin_note: str


class WriterInput(BaseModel):
    id: int
    company: str
    person: Person
    facts: list[Fact] = Field(min_length=1)   # fact_1, fact_2, ... in this order
    my_project: Project
    about_me: AboutMe
    goal: str
    mail_angle: str
    demo_offer: str
    hints: Hints
    mail_length: Literal["short", "full"]
    fix_notes: str | None = None
    previous_draft: Draft | None = None


class Claim(BaseModel):
    text: str
    source: str  # "fact_1".."fact_3", "my_project" or "profile"; checked in code


class WriterOutput(BaseModel):
    """Subject and main text only. Code adds the resume link, the opt-out line, the name
    and the phone, and sets cv_version (the matched field id)."""
    subject: str
    body: str
    fit_line: str                    # ONE sentence linking one company fact to my_project;
    #                                  must appear in the body (checked in code)
    claims: list[Claim]
    linkedin_note: str


class CheckerInput(BaseModel):
    id: int
    subject: str
    body: str
    linkedin_note: str
    claims: list[Claim]
    facts: list[Fact]
    project: Project                 # the project the mail is about, with its status
    profile: dict                    # strategy.allowed_profile(): an allow-list


class ClaimCheck(BaseModel):
    text: str
    status: Literal["supported", "not_supported"]
    proof: str | None = None


class Scores(BaseModel):
    """Checker's marks, 0 (bad) to 2 (good). Any 0, or a total below 6, means fix (in code)."""
    specific: int = Field(ge=0, le=2)           # specific to this company
    reason_to_fit: int = Field(ge=0, le=2)      # a clear reason Aravind fits
    natural_english: int = Field(ge=0, le=2)    # sounds like a student, not a brochure
    easy_to_answer: int = Field(ge=0, le=2)     # one easy question


class CheckerOutput(BaseModel):
    id: int
    result: Literal["pass", "fix", "hold"]
    scores: Scores
    claims: list[ClaimCheck]
    missing_claims: list[ClaimCheck] = Field(default_factory=list)  # in the mail, not listed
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
Code checks on each draft before Checker (`check.code_problems`, 0 tokens; SYSTEM_DESIGN.md
3.14). Before any check, special dashes, hyphens, spaces and quotes in the draft, facts,
profile and proofs become plain ones (`check.norm`). Then: main text 65 to 100 words, subject at most 60 characters, LinkedIn note under 200;
"Hi <first name>," or "Hi <Company> team,"; the company named and no other company; "paid";
no placeholder; "we" / "our" / "us" only inside a question (a company fact is told as you /
your / the company name); no 8-word run copied from a fact quote; `fit_line` is one sentence
of at most 35 words and appears word for word in the body; the subject has "paid" or
"intern", is about their product or problem and never names my project; a project in
development is said to be in development; no link or email written by the AI (code adds the only link, at most 2 in
all); every number in a fact quote, the allowed profile, the demo offer or the goal; every
claim's source is `fact_N`, `my_project` or `profile`, with at least one fact and one
my_project claim; the status verb; no other project or job; "in simulation" for simulation
numbers; no "v1" / "did not sell", pay amounts, promises to build, clichés or buzzwords; one
question; no 8-word run copied from a sample. A code failure uses up the one allowed fix
(the Checker is skipped for that draft).

Checker must also look for claims in the body that Writer left off its `claims` list
(`missing_claims`), and score 0 to 2 for: specific to this company, clear reason I fit,
natural English, easy to answer. Code (`check.judge`) turns any 0, or a total below 6, into
"fix". Code (`check.judge`) treats a "supported" claim whose proof is not an
exact piece of a fact quote or profile value as not supported, and a listed problem as
never a pass.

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
