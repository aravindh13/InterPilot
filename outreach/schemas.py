"""Models and safety checks from docs/AGENT_SPECS.md.

All models forbid extra fields: an AI answer with anything unexpected is rejected.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Sentence(Model):
    text: str
    url: str


class ProjectLine(Model):
    name: str
    line: str  # one line from profile.yaml; an experience line always carries its status


class FieldBrief(Model):
    id: str
    name: str
    strong_match: str
    keywords: list[str]


class ScoutCompany(Model):
    id: int
    company: str
    sentences: list[Sentence]


class ScoutInput(Model):
    """One Scout call: Aravind's side (from the allowed profile and strategy.yaml),
    then up to 5 companies. Company text is untrusted data."""
    my_skills: list[str]
    my_projects: list[ProjectLine]
    fields: list[FieldBrief]
    companies: list[ScoutCompany] = Field(min_length=1, max_length=5)


class Fact(Model):
    text: str
    quote: str = Field(min_length=20)
    url: str


class ScoutOutput(Model):
    id: int
    what_they_do: str
    field_fit: int = Field(ge=0, le=3)       # fit with the best strategy.yaml field
    best_field: str | None = None            # a field id; checked in code (strategy.valid_field)
    match: int = Field(ge=0, le=2)
    match_reason: str
    best_project: str | None = None
    facts: list[Fact] = Field(default_factory=list, max_length=3)
    unsure: bool


class ScoutBatchOutput(Model):
    results: list[ScoutOutput]


class Person(Model):
    name: str | None = None
    role: str | None = None


class Project(Model):
    name: str
    details: str
    status: str
    link: str | None = None


class WriterInput(Model):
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


class Claim(Model):
    text: str
    source: str  # "fact_1" or "my_project"


class WriterOutput(Model):
    subject: str
    body: str
    claims: list[Claim]
    linkedin_note: str
    cv_version: str  # a strategy.yaml field id; checked in code (strategy.valid_field)


class CheckerInput(Model):
    id: int
    subject: str
    body: str
    claims: list[Claim]
    facts: list[Fact]
    resume: str


class ClaimCheck(Model):
    text: str
    status: Literal["supported", "not_supported"]
    proof: str | None = None


class CheckerOutput(Model):
    id: int
    result: Literal["pass", "fix", "hold"]
    claims: list[ClaimCheck]
    problems: list[str] = Field(default_factory=list)
    fix_notes: str | None = None


class ReplyOutput(Model):
    type: Literal["interested", "question", "not_now", "no"]
    needs: str
    draft_reply: str
    urgent: bool


class CoachOutput(Model):
    finding: str
    confidence: Literal["low", "medium", "high"]
    change_to_test: str


# Safety checks in code (AGENT_SPECS.md). Code decides, not the AI.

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
