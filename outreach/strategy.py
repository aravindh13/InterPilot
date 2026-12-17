"""private/strategy.yaml: Aravind's 1-3 target fields, made from his profile.

Each field says which companies to look for, which website words matter, who to contact
and how to pitch. It is never a source of facts (claims still need profile.yaml or a
quote) and it can never set a safety rule: those live in code only.
"""

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

# Safety rules are fixed in code. A strategy file that names any of them is refused.
SAFETY_KEYS = frozenset({
    "daily_limit", "daily_new_limit", "sending_hours", "send_hours", "pause", "approval",
    "require_approval", "mode", "do_not_contact", "proof", "max_contacts", "follow_ups",
})


class StrategyError(Exception):
    pass


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Support(_Model):
    skills: list[str] = Field(min_length=1)
    projects: list[str] = Field(min_length=1)
    experience: list[str] = Field(default_factory=list)


class TargetField(_Model):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    name: str
    company_types: list[str] = Field(min_length=1)
    search_words: list[str] = Field(min_length=1)
    website_keywords: list[str] = Field(min_length=1)
    strong_match: str
    contact_roles: list[str] = Field(min_length=1)
    best_projects: list[str] = Field(min_length=1)
    supported_by: Support
    mail_angle: str
    demo_offer: str
    resume_link: str


class Strategy(_Model):
    version: int
    fields: list[TargetField] = Field(min_length=1, max_length=3)


def _safety_keys(data, path="") -> list[str]:
    found = []
    if isinstance(data, dict):
        for k, v in data.items():
            if str(k).lower() in SAFETY_KEYS:
                found.append(f"{path}{k}")
            found += _safety_keys(v, f"{path}{k}.")
    elif isinstance(data, list):
        for i, v in enumerate(data):
            found += _safety_keys(v, f"{path}{i}.")
    return found


def _todo(v) -> bool:
    return v is None or (isinstance(v, str) and v.strip().upper().startswith("TODO"))


def check_support(strategy: Strategy, profile: dict) -> None:
    """Every field must stand on real skills and real, described projects."""
    skills = {str(s).lower() for s in profile.get("skills") or [] if not _todo(s)}
    projects = {str(p.get("name")).lower() for p in profile.get("projects") or []
                if isinstance(p, dict) and not _todo(p.get("details"))}
    companies = {str(e.get("company")).lower() for e in profile.get("experience") or []
                 if isinstance(e, dict)}
    ids = [f.id for f in strategy.fields]
    if len(ids) != len(set(ids)):
        raise StrategyError("two fields have the same id")
    for f in strategy.fields:
        sup = f.supported_by
        for s in sup.skills:
            if s.lower() not in skills:
                raise StrategyError(f"field {f.id}: skill {s!r} is not in profile.yaml")
        for p in sup.projects:
            if p.lower() not in projects:
                raise StrategyError(f"field {f.id}: project {p!r} is not in profile.yaml "
                                    "or has no details")
        for e in sup.experience:
            if e.lower() not in companies:
                raise StrategyError(f"field {f.id}: experience {e!r} is not in profile.yaml")
        if not {p.lower() for p in f.best_projects} <= {p.lower() for p in sup.projects}:
            raise StrategyError(f"field {f.id}: best_projects must be in supported_by.projects")
        if not (_todo(f.resume_link) or f.resume_link.startswith("https://")):
            raise StrategyError(f"field {f.id}: resume_link must be TODO or an https link")


def parse_strategy(data, profile: dict) -> Strategy:
    bad = _safety_keys(data)
    if bad:
        raise StrategyError("safety rules are set in code only: " + ", ".join(bad))
    try:
        strategy = Strategy.model_validate(data)
    except ValidationError as e:
        lines = [f"{'.'.join(map(str, err['loc']))}: {err['msg']}"
                 for err in e.errors(include_input=False, include_url=False)]
        raise StrategyError("bad strategy.yaml:\n  " + "\n  ".join(lines)) from None
    check_support(strategy, profile)
    return strategy


def load_strategy(path: Path, profile: dict) -> Strategy:
    if not Path(path).exists():
        raise StrategyError(f"{path} is missing; write it from profile.yaml first")
    with open(path, encoding="utf-8") as f:
        return parse_strategy(yaml.safe_load(f), profile)


def allowed_profile(profile):
    """The profile an AI may see: no code_only block, no target_not_achieved anywhere."""
    if isinstance(profile, dict):
        return {k: allowed_profile(v) for k, v in profile.items()
                if k not in ("code_only", "target_not_achieved")}
    if isinstance(profile, list):
        return [allowed_profile(v) for v in profile]
    return profile


def keywords(strategy: Strategy) -> list[str]:
    seen: dict[str, None] = {}
    for f in strategy.fields:
        for w in f.website_keywords:
            seen.setdefault(w.lower().strip(), None)
    return [w for w in seen if w]


def field_ids(strategy: Strategy) -> list[str]:
    return [f.id for f in strategy.fields]


def valid_field(name: str | None, strategy: Strategy) -> bool:
    """Scout's best_field and Writer's cv_version must name a field in the file."""
    return name in field_ids(strategy)
