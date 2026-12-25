"""private/strategy.yaml: the user's 1-4 target fields, made from their profile.

Each field says which companies to look for, which website words matter, who to contact
and how to pitch. It is never a source of facts (claims still need profile.yaml or a
quote) and it can never set a safety rule: those live in code only.
"""

import hashlib
import json
import re
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from outreach import personal
from outreach.config import NOT_UTF8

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
    projects: list[str] = Field(default_factory=list)      # at least one project or one job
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
    fields: list[TargetField] = Field(min_length=1, max_length=4)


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
    """Every field must stand on real skills and on a real, described project or job."""
    skills = {str(s).lower() for s in profile.get("skills") or [] if not _todo(s)}
    projects = {str(p.get("name")).lower() for p in profile.get("projects") or []
                if isinstance(p, dict) and not _todo(p.get("details"))}
    companies = {str(e.get("company")).lower() for e in profile.get("experience") or []
                 if isinstance(e, dict)}
    jobs = {str(e["company"]).lower() for e in profile.get("experience") or []
            if isinstance(e, dict) and e.get("company") and _keep(e.get("facts"))}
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
        if not sup.projects and not {e.lower() for e in sup.experience} & jobs:
            raise StrategyError(f"field {f.id}: it needs one of your projects, or a job with facts")
        allowed_best = {p.lower() for p in sup.projects} | {e.lower() for e in sup.experience}
        if not {p.lower() for p in f.best_projects} <= allowed_best:
            raise StrategyError(f"field {f.id}: best_projects must be supporting projects "
                                "or experience")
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
    try:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except UnicodeDecodeError:
        raise StrategyError(NOT_UTF8.format(Path(path).name)) from None
    except yaml.YAMLError as e:
        raise StrategyError(f"{Path(path).name} has a typing mistake: {' '.join(str(e).split())}") from None
    return parse_strategy(data, profile)


# The ONLY profile fields an AI may see. Everything else (code_only, target_not_achieved,
# name, college, cgpa, links, fields added later ...) is blocked by default.
_ALLOWED = {
    "skills": None,
    "target_roles": None,
    "education": {"degree", "status"},
    "experience": {"company", "role", "facts", "status", "tools"},
    "projects": {"name", "short_name", "details", "tools", "status", "result", "link"},
}


def _keep(v):
    """Drop TODO values and TODO list items; None if nothing is left."""
    if _todo(v):
        return None
    if isinstance(v, list):
        kept = [x for x in (_keep(i) for i in v) if x is not None]
        return kept or None
    if isinstance(v, dict):
        kept = {k: x for k, x in ((k, _keep(i)) for k, i in v.items()) if x is not None}
        return kept or None
    return v


def _pick(d, keys: set[str]):
    return _keep({k: v for k, v in d.items() if k in keys}) if isinstance(d, dict) else None


def allowed_profile(profile: dict) -> dict:
    """An allow-list copy of the profile for AI calls. TODO values are left out, and so is every
    phone number, email and address written inside a text."""
    out = {}
    for field, keys in _ALLOWED.items():
        v = personal.strip(profile.get(field))
        if keys is None:
            v = _keep(v)
        elif isinstance(v, list):
            v = _keep([_pick(item, keys) for item in v])
        else:
            v = _pick(v, keys)
        if v is not None:
            out[field] = v
    return out


def profile_version(profile: dict, strategy: Strategy) -> str:
    """Changes when the allowed profile or the strategy changes (cache key, refresh).
    The resume links are left out: a new link changes no score and no AI answer; it only
    updates the unsent mails by code (approve.relink)."""
    data = strategy.model_dump()
    for f in data["fields"]:
        f["resume_link"] = "TODO"
    blob = json.dumps({"profile": allowed_profile(profile), "strategy": data},
                      sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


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


# ---------------------------------------------------------------- AI suggestion (Phase 4)

HEADER = """\
# Your 1-4 target fields, made from the allowed fields of private/profile.yaml
# (never code_only, never target_not_achieved).
#
# This file is NOT a source of facts: every claim in a mail still needs profile.yaml
# or an exact quote with a URL. It can NEVER set a safety rule (proof for facts, daily
# limit, sending hours, PAUSE, do-not-contact, no second first mail, approval in
# review mode): those live in code, and outreach/strategy.py refuses any file that tries.
"""

SUGGEST_SYSTEM = """You write a job-search strategy for a student who wants a
PAID internship. You get only the allowed parts of their profile.

Return 1 to 4 target fields. Each field:
- id: lowercase words joined by _, name: a short title
- company_types, search_words (for a Google Maps search), website_keywords (lowercase
  words or short phrases that appear on such companies' websites)
- strong_match: one sentence describing a company that fits this field very well
- contact_roles: who to write to
- supported_by: skills copied exactly from their skills list, projects copied exactly from
  their projects list (each with details), experience companies copied exactly from their
  experience list. At least one project, or one job with facts if no project fits
- best_projects: names taken only from that field's supported_by projects or experience
- mail_angle: one or two sentences using ONLY words and facts from their profile. Never add
  numbers, users or results that are not in the profile. Keep every status as written
  (for example "not live").
- demo_offer: "a 15-minute call to walk through <one best project>"
- resume_link: "TODO"

A field with no supporting project or job must not be returned. Never include limits, sending
times, approval, pause or contact rules: those are set in code."""


def _problem(s: Strategy, profile: dict) -> str | None:
    try:
        parse_strategy(s.model_dump(), profile)
    except StrategyError as e:
        return str(e)
    return None


def suggest(client, profile: dict, current: Strategy | None, budget,
            model: str = "claude-sonnet-5-5") -> Strategy | None:
    """Ask the AI for a strategy from the allowed profile only. Same checks as a file.
    Returns None if it fails twice. Resume links are kept from the current file."""
    from outreach import llm

    context = json.dumps({"profile": allowed_profile(profile),
                          "keep_these_ids_if_they_still_fit":
                              [f.id for f in current.fields] if current else []},
                         ensure_ascii=False, indent=1)
    ans = llm.call_agent(client, model=model, system=SUGGEST_SYSTEM, context=context,
                         untrusted=None, output_model=Strategy, budget=budget,
                         max_tokens=8000, effort="medium",
                         check=lambda s: _problem(s, profile))
    if ans.data is None:
        return None
    links = {f.id: f.resume_link for f in current.fields} if current else {}
    data = ans.data.model_dump()
    for f in data["fields"]:
        f["resume_link"] = links.get(f["id"], "TODO")  # set by the user, never by the AI
    return parse_strategy(data, profile)


def render(strategy: Strategy) -> str:
    return HEADER + yaml.safe_dump(strategy.model_dump(), sort_keys=False,
                                   allow_unicode=True, width=90)


def diff(old_text: str, new_text: str) -> str:
    import difflib
    return "".join(difflib.unified_diff(old_text.splitlines(keepends=True),
                                        new_text.splitlines(keepends=True),
                                        "strategy.yaml (now)", "strategy.yaml (suggested)"))


def save(path: Path, text: str, backup_dir: Path) -> Path | None:
    """Back up the old file, then write. Only call this after the user said yes."""
    from datetime import datetime

    backup = None
    if Path(path).exists():
        backup_dir.mkdir(parents=True, exist_ok=True)
        backup = backup_dir / f"strategy-{datetime.now():%Y%m%d-%H%M%S}.yaml"
        backup.write_bytes(Path(path).read_bytes())
    tmp = Path(path).with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
    return backup


# ---------------------------------------------------------------- resume link (Phase 7)

_LOGIN_HOSTS = {"accounts.google.com", "login.microsoftonline.com", "login.live.com"}
_LOGIN_PATH = re.compile(r"/(login|signin|sign-in|servicelogin|sso|auth)(/|$|\?)", re.I)
_LOGIN_FORM = re.compile(r"""type\s*=\s*["']?password""", re.I)


def fetch_page(url: str) -> tuple[int, str, str]:
    """(status, final url, start of the page) after redirects. The only network call here."""
    import requests
    r = requests.get(url, timeout=15, allow_redirects=True,
                     headers={"User-Agent": "InternPilot-link-check"})
    html = r.text[:50_000] if "html" in r.headers.get("content-type", "") else ""
    return r.status_code, r.url, html


def check_link(url: str, fetch=fetch_page) -> None:
    """A resume link must be https and open without a login. Raises StrategyError."""
    from urllib.parse import urlsplit
    parts = urlsplit(url.strip())
    if parts.scheme != "https" or not parts.netloc or url != url.strip() or " " in url:
        raise StrategyError("the resume link must be one https:// link")
    try:
        status, final, html = fetch(url)
    except Exception as e:
        raise StrategyError(f"could not open the link: {type(e).__name__}") from None
    end = urlsplit(final)
    if status != 200:
        raise StrategyError(f"the link answers {status}: it must open without a login")
    if end.hostname in _LOGIN_HOSTS or _LOGIN_PATH.search(end.path or "") or _LOGIN_FORM.search(html):
        raise StrategyError("the link asks for a login: share it so anyone with the link can open")


def set_resume_link(path: Path, profile: dict, url: str, field_id: str | None = None,
                    fetch=fetch_page, backup_dir: Path | None = None) -> list[str]:
    """Set resume_link for every field, or one. Edits only those lines (comments stay), checks
    the whole file again, keeps a backup. Returns the field ids changed."""
    check_link(url, fetch)
    text = Path(path).read_text(encoding="utf-8")
    ids = field_ids(parse_strategy(yaml.safe_load(text), profile))
    if field_id is not None and field_id not in ids:
        raise StrategyError(f"no field {field_id!r}: use one of {', '.join(ids)}")
    out, current, changed = [], None, []
    for line in text.splitlines(keepends=True):
        if m := re.match(r"\s*- id:\s*(\S+)", line):
            current = m.group(1).strip("\"'")
        if (m := re.match(r"(\s*resume_link:)", line)) and field_id in (None, current):
            eol = "\n" if line.endswith("\n") else ""
            line = f"{m.group(1)} {json.dumps(url)}{eol}"
            changed.append(current)
        out.append(line)
    new = "".join(out)
    parse_strategy(yaml.safe_load(new), profile)   # the saved file passes the same checks
    save(Path(path), new, backup_dir or Path(path).parent / "strategy.backups")
    return changed


def main(argv: list[str] | None = None) -> None:
    import argparse

    from outreach import db, llm
    from outreach.config import ROOT, load_profile, load_settings

    p = argparse.ArgumentParser(prog="python -m outreach.strategy")
    p.add_argument("--suggest", action="store_true",
                   help="ask the AI for a strategy from the profile; save only after yes")
    p.add_argument("--resume-link", metavar="URL",
                   help="set the resume link (https, opens without a login); unsent mails follow")
    p.add_argument("--field", metavar="ID", help="with --resume-link: one field only")
    args = p.parse_args(argv)
    path = ROOT / "private" / "strategy.yaml"
    profile = load_profile(ROOT / "private" / "profile.yaml")
    if args.resume_link:
        from outreach import approve
        try:
            changed = set_resume_link(path, profile, args.resume_link, args.field)
        except StrategyError as e:
            print(f"stopped: {e} (nothing changed)")
            return
        settings = load_settings()
        conn = db.connect(settings.db_path)
        db.init_db(conn)
        res = approve.relink(conn, load_strategy(path, profile), set(changed))
        print(f"resume link set for: {', '.join(changed)}")
        print(f"{res['updated']} unsent mails updated by code (no AI); "
              f"{res['approval_removed']} lost their approval: run python -m outreach.approve")
        return
    current = None
    try:
        current = load_strategy(path, profile)
        print(f"strategy.yaml is valid: {', '.join(field_ids(current))}")
    except StrategyError as e:
        print(f"strategy.yaml: {e}")
    if not args.suggest:
        return
    settings = load_settings()
    budget = llm.Budget(settings.max_tokens_per_run)
    try:
        conn = db.connect(settings.db_path)
        db.init_db(conn)
        new = suggest(llm.make_provider(settings, conn), profile, current, budget,
                      settings.strategy_model)
    except db.Stop as e:
        print(f"stopped: {e} (nothing changed)")
        return
    if new is None:
        print(f"the AI did not give a valid strategy (nothing changed); {budget.used} tokens")
        return
    old_text = path.read_text(encoding="utf-8") if path.exists() else ""
    new_text = render(new)
    print(diff(old_text, new_text) or "no change")
    print(f"{budget.used} tokens used")
    if input("Save this strategy? [y/N] ").strip().lower() in ("y", "yes"):
        backup = save(path, new_text, ROOT / "private" / "strategy.backups")
        print(f"saved; old file kept as {backup}" if backup else "saved")
        print("Run python -m outreach.read --repick and python -m outreach.refresh next.")
    else:
        print("nothing changed")


if __name__ == "__main__":
    main()
