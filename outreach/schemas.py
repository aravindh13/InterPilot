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
    """One Scout call: the user's side (from the allowed profile and strategy.yaml),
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
    """The ONE project or job the mail is about. `pitch` is fixed text the user approved
    (private/pitches.yaml); the AI never writes or changes it."""
    name: str
    status: str
    verb: str                        # "I built" | "I'm building" | "I designed" | "I work on" |
    #                                  "I worked on"
    pitch: str
    short_name: str | None = None   # profile.yaml short_name: the pitch may use it instead


class Hints(Model):
    """Scout's guesses: hints for the angle, never proof, never stated as facts."""
    what_they_do: str
    match_reason: str


class WriterOutput(Model):
    """Only the company part. Code builds the rest of the mail around it (SYSTEM_DESIGN 3.14)."""
    topic: str                       # 2 to 6 words about their product; code builds the subject
    opener: str                      # one sentence about one specific fact
    hard_part_options: list[str] = Field(min_length=3, max_length=3)   # 3 different sentences:
    #   a specific difficulty in THEIR product, as an opinion; never about me. Code drops the
    #   ones that break a rule and the Checker picks the most specific.
    fact_used: Literal["fact_1", "fact_2", "fact_3"]


class WriterInput(Model):
    id: int
    company: str
    person: Person
    facts: list[Fact] = Field(min_length=1)   # fact_1, fact_2, ... in this order
    my_pitch: str                    # fixed text about me; the AI must not repeat it
    about_me: str                    # fixed text; the AI must not repeat it
    hints: Hints
    fix_notes: str | None = None
    previous_draft: WriterOutput | None = None


class CheckerInput(Model):
    id: int
    topic: str
    opener: str
    options: dict[str, str]          # option_1.. : the hard_part lines that passed the code checks
    fact_used: str
    facts: list[Fact]
    new_words: list[str]             # opener words that are not in the fact_used quote (code)
    second_look: str | None = None   # set when its last answer contradicted itself


class Mark(Model):
    score: int = Field(ge=0, le=2)
    reason: str | None = None        # required for any score below 2 (checked in code)


class Scores(Model):
    """Checker's marks, 0 (bad) to 2 (good). Any 0, or a total below 6, means fix (in code)."""
    specific: Mark                   # opener is about THIS company
    topic: Mark                      # the topic is true and specific to their product
    hard_part: Mark                  # names a specific difficulty someone building it knows
    natural_english: Mark            # a friendly student, not a brochure


class PartCheck(Model):
    part: Literal["topic", "opener", "hard_part"]
    status: Literal["supported", "not_supported"]
    proof: str | None = None         # exact words from a fact quote (opener: the fact used)
    reason: str | None = None        # required when not_supported (checked in code)


class OptionCheck(Model):
    option: str                      # one of CheckerInput.options
    status: Literal["supported", "not_supported"]   # every product or feature it names is in a fact
    proof: str | None = None         # exact words from a fact quote for what it names
    reason: str | None = None        # required when not_supported (checked in code)


class WordCheck(Model):
    word: str                        # one of CheckerInput.new_words
    verdict: Literal["accept", "reject"]
    reason: str | None = None        # required for reject (checked in code)


class CheckerOutput(Model):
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
