# Agent specs

All output is validated with Pydantic. Bad JSON: retry once, then hold.
Code counts words, characters and limits, not AI. The models below are not run yet.

| Agent | Version | Model | Gets | Must not get |
|---|---|---|---|---|
| Strategy | 1 (Phase 4, `strategy --suggest`) | strong (`STRATEGY_MODEL`) | `strategy.allowed_profile(profile)` (an allow-list) and the current field ids | `code_only`, `target_not_achieved`, anything off the allow-list, any website text |
| Scout | 1 | small | 5-8 sentences, scoring rules, skills, the fields from `strategy.yaml` (fixed prompt part) | full resume |
| Writer | 1 | strong | facts, the matched field's mail angle, demo offer and projects, goal, samples (tone only) | whole website |
| Checker | 1 | small | mail, facts with quotes, resume | Writer's reasoning |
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
    name: str | None = None
    role: str | None = None


class Project(BaseModel):
    name: str
    details: str
    status: str
    link: str | None = None


class WriterInput(BaseModel):
    id: int
    company: str
    person: Person
    what_they_do: str
    facts: list[Fact] = Field(min_length=1)
    match_reason: str
    my_project: Project
    goal: str
    samples: list[str]
    fix_notes: str | None = None


class Claim(BaseModel):
    text: str
    source: str  # "fact_1" or "my_project"


class WriterOutput(BaseModel):
    subject: str
    body: str
    claims: list[Claim]
    linkedin_note: str
    cv_version: str  # a strategy.yaml field id; checked in code (strategy.valid_field)


class CheckerInput(BaseModel):
    id: int
    subject: str
    body: str
    claims: list[Claim]
    facts: list[Fact]
    resume: str


class ClaimCheck(BaseModel):
    text: str
    status: Literal["supported", "not_supported"]
    proof: str | None = None


class CheckerOutput(BaseModel):
    id: int
    result: Literal["pass", "fix", "hold"]
    claims: list[ClaimCheck]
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
    bad = any(c.status == "not_supported" for c in out.claims)
    if out.result == "hold":
        return "hold"
    if bad or out.result == "fix":
        return "fix" if tries == 0 else "hold"
    return "pass"
```
Run these code checks on each mail before Checker: under 120 words, LinkedIn note under
200 characters, no `[link]` or `{{name}}` left, right name and company, links work.
A code failure uses up the one allowed fix.

Checker must also look for claims in the body that Writer left off its `claims` list.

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
