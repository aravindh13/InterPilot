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
    first_name: str | None = None   # never the last name, never the email
    role: str | None = None


class Project(Model):
    """The ONE project or job the mail talks about, with its status and the verb it allows."""
    name: str
    details: str
    status: str
    verb: str                        # "I built" | "I'm building" | "I designed" | "I work on"
    result: str | None = None


class AboutMe(Model):
    degree: str | None = None
    year: str | None = None


class Hints(Model):
    """Scout's guesses: hints for the angle, never proof, never stated as facts."""
    what_they_do: str
    match_reason: str


class Draft(Model):
    subject: str
    body: str
    linkedin_note: str


class WriterInput(Model):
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


class Claim(Model):
    text: str
    source: str  # "fact_1".."fact_3", "my_project" or "profile"; checked in code


class WriterOutput(Model):
    """Subject and main text only. Code adds the resume link, the opt-out line, the name
    and the phone, and sets cv_version (the matched field id)."""
    subject: str
    body: str
    fit_line: str                    # ONE sentence linking one company fact to my_project;
    #                                  must appear in the body (checked in code)
    claims: list[Claim]
    linkedin_note: str


class CheckerInput(Model):
    id: int
    subject: str
    body: str
    linkedin_note: str
    claims: list[Claim]
    facts: list[Fact]
    project: Project                 # the project the mail is about, with its status
    profile: dict                    # strategy.allowed_profile(): an allow-list


class ClaimCheck(Model):
    text: str
    status: Literal["supported", "not_supported"]
    proof: str | None = None


class Scores(Model):
    """Checker's marks, 0 (bad) to 2 (good). Any 0, or a total below 6, means fix (in code)."""
    specific: int = Field(ge=0, le=2)           # specific to this company
    reason_to_fit: int = Field(ge=0, le=2)      # a clear reason Aravind fits
    natural_english: int = Field(ge=0, le=2)    # sounds like a student, not a brochure
    easy_to_answer: int = Field(ge=0, le=2)     # one easy question


class CheckerOutput(Model):
    id: int
    result: Literal["pass", "fix", "hold"]
    scores: Scores
    claims: list[ClaimCheck]
    missing_claims: list[ClaimCheck] = Field(default_factory=list)  # in the mail, not listed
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
    """A claim left off the list counts as bad even if it is true: every claim needs a source."""
    bad = any(c.status == "not_supported" for c in out.claims) or bool(out.missing_claims)
    if out.result == "hold":
        return "hold"
    if bad or out.result == "fix":
        return "fix" if tries == 0 else "hold"
    return "pass"
