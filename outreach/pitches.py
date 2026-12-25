"""private/pitches.yaml: fixed text about the user that they approved. The AI never writes it.

    pitches:            # one per project or job, keyed by its profile name ("Acme" matches
      Acme: "..."       # "Acme (Acme Labs Ltd)"); TODO = not usable yet
    about_me: "..."
    questions: ["...?", "...?", "...?"]

A pitch is used only if it matches its project's status and facts in profile.yaml
(pitch_problem). Code puts these sentences into the mail word for word (SYSTEM_DESIGN 3.14).
"""

import re
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from outreach import check, personal
from outreach.config import NOT_UTF8


class PitchError(Exception):
    pass


class Pitches(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pitches: dict[str, str]
    about_me: str
    questions: list[str] = Field(min_length=1)


# Start of the profile status -> (status, the only verb allowed). Anything else (TODO, empty,
# "accepted offer ...") is not usable: that project is never put in a mail.
STATUSES = [
    (("finished", "completed", "done"), "finished", "I built"),
    (("in development",), "in development", "I'm building"),
    (("design only",), "design only", "I designed"),
    (("current role",), "current role", "I work on"),
    (("past role",), "past role", "I worked on"),      # a finished job or internship
]

# Words in a project or job name that do not identify it (ignored by the other-work check).
_GENERIC = {"powered", "ai-powered", "intelligent", "large-scale", "large", "scale",
            "adaptive", "flow", "optimization", "system", "systems", "platform", "project",
            "projects", "tools", "labs", "data", "model", "work", "super", "with",
            "based", "using", "from", "into", "team", "agent", "agents", "agentic", "lab",
            "and", "the", "for", "app", "apps", "tool", "website", "websites", "site", "web",
            "webpage", "page", "pages", "dashboard", "dashboards", "portal", "store", "shop",
            "design", "designs", "redesign", "report", "reports", "analysis", "analyzer",
            "management", "manager", "monitoring", "monitor", "automatic", "automated", "smart",
            "online", "mobile", "digital", "machine", "device", "prototype", "study", "tracker",
            "tracking", "detection", "detector", "prediction", "controller", "control", "kit",
            "branding", "brand", "poster", "campaign", "portfolio", "game", "clone", "mini",
            "part", "parts", "printed", "powered", "low-cost", "cost", "low", "new", "my"}
_ORDINAL = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "1st": 1, "2nd": 2,
            "3rd": 3, "4th": 4, "5th": 5, "1": 1, "2": 2, "3": 3, "4": 4, "5": 5,
            "i": 1, "ii": 2, "iii": 3, "iv": 4, "v": 5}


def _todo(v) -> bool:
    return v is None or (isinstance(v, str) and v.strip().upper().startswith("TODO"))


def status_verb(status: str | None) -> tuple[str, str] | None:
    s = (status or "").strip().lower()
    for starts, key, verb in STATUSES:
        if s.startswith(starts):
            return key, verb
    return None


def work_items(ap: dict) -> dict[str, dict]:
    """Projects and jobs in the allowed profile, by lower-case name."""
    items = {}
    for p in ap.get("projects", []):
        if p.get("name"):
            items[p["name"].lower()] = {"name": p["name"], "status": p.get("status"),
                                        "short_name": p.get("short_name"),
                                        "text": " ".join(check.flatten(p))}
    for e in ap.get("experience", []):
        if e.get("company"):
            items[e["company"].lower()] = {"name": e["company"], "status": e.get("status"),
                                           "text": " ".join(check.flatten(e))}
    return items


def other_work_words(ap: dict, name: str, keep_text: str) -> set[str]:
    # ponytail: name words of every other project or job; words that also appear in keep_text
    # (this project, the facts, the company) are skipped. Add words if real mails slip through.
    keep = set(check.words(keep_text))
    out = set()
    for key, item in work_items(ap).items():
        if key == name.lower():
            continue
        for w in re.findall(r"[a-z][a-z-]+", item["name"].lower()):
            if len(w) >= 3 and w not in _GENERIC and w not in keep:
                out.add(w)
    return out


def load_pitches(path: Path) -> Pitches:
    if not Path(path).exists():
        raise PitchError(f"{path} is missing: write your approved pitches first")
    try:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    except UnicodeDecodeError:
        raise PitchError(NOT_UTF8.format(Path(path).name)) from None
    except yaml.YAMLError as e:
        raise PitchError(f"{Path(path).name} has a typing mistake: {' '.join(str(e).split())}") from None
    try:
        p = Pitches.model_validate(data)
    except ValidationError as e:
        lines = [f"{'.'.join(map(str, x['loc']))}: {x['msg']}"
                 for x in e.errors(include_input=False, include_url=False)]
        raise PitchError("bad pitches.yaml:\n  " + "\n  ".join(lines)) from None
    return Pitches(pitches={k: check.norm(str(v)).strip() for k, v in p.pitches.items()},
                   about_me=check.norm(p.about_me).strip(),
                   questions=[check.norm(q).strip() for q in p.questions])


def find_pitch(pitches: Pitches, name: str) -> str | None:
    """The pitch for a profile name: same key, or the name's part before "(" ("Acme")."""
    want = {name.strip().lower(), name.split("(")[0].strip().lower()}
    for k, v in pitches.pitches.items():
        if k.strip().lower() in want:
            return v
    return None


def _year(text: str) -> int | None:
    """The year of study: the number next to "year" ("third-year", "3rd year", "Year 3", "III
    year"), or worked out from the semester ("5th semester" is year 3). None = not said."""
    ws = re.findall(r"\w+", text.lower())
    for unit in ("year", "semester", "sem"):
        for i, w in enumerate(ws):
            if w == unit:
                n = next((_ORDINAL[x] for x in (*ws[max(0, i - 1):i], *ws[i + 1:i + 2]) if x in _ORDINAL), None)
                n = n or (int(ws[i - 1][0]) if i and re.fullmatch(r"[6-9]th", ws[i - 1]) else None)
                if n:
                    return n if unit == "year" else (n + 1) // 2
    return None


def _common(text: str, label: str, never=()) -> str | None:
    """Rules every fixed sentence obeys, as the AI's do."""
    for rx, what in ((check._PLACEHOLDER, "a placeholder"), (check._LINK, "a link or email"),
                     (check._PAY, "pay"),
                     (check._PROMISE, "a promise to build")):
        if rx.search(text):
            return f"{label} has {what}"
    if what := personal.found(text):
        return f"{label} has {what}: only the signature shows contact details"
    if hit := check.never_hit(text, never):
        return f'{label} has "{hit}", which is on your never-mention list'
    return check.we_problem(text, label)


def pitch_problem(name: str, text: str | None, item: dict, ap: dict,
                  never=()) -> str | None:
    """None if this approved pitch may be used for this project or job; else why not."""
    if _todo(text):
        return f"{name}: pitch is TODO"
    sv = status_verb(item.get("status"))
    if sv is None:
        return f"{name}: project status missing"
    status, verb = sv
    low = text.lower()
    short = item.get("short_name")
    names = check.project_names(name) | ({short.strip().lower()} if short else set())
    if not any(check.named(n, low) for n in names):
        return f"{name}: the pitch does not name {name}"
    if not re.search(check._VERB_RE[verb], low):
        also = {"I built": ' (or "I made", "I designed", "I wrote", "I organised")',
                "I'm building": ' (or "I\'m making", "I\'m designing", "I\'m writing")'}
        return f'{name}: status is "{item["status"]}", the pitch must say "{verb}"' + also.get(verb, "")
    if verb != "I built" and check._BUILT.search(text):
        return f'{name}: "{check._BUILT.search(text).group(0)}" does not match its status'
    if status == "in development" and not check._DEVELOPING.search(text):
        return f"{name}: the pitch must say it is still in development"
    if why := _common(text, f"{name} pitch", never):
        return why
    extra = check.numbers(text) - check.numbers(item.get("text", ""))
    if extra:
        return f"{name}: number {', '.join(sorted(extra))} is not in profile.yaml"
    own = item.get("text", "") + " " + name
    for w in sorted(other_work_words(ap, name, own)):       # "weather" is a word, "Weather" a name
        if check.like_a_name(w, text):
            return f"{name}: the pitch names other work ({w})"
    for other in work_items(ap).values():
        for n in check.project_names(other["name"]) | {(other.get("short_name") or "").lower()}:
            if n not in _GENERIC and n not in names and not check.named(n, own) and check.named(n, low):
                return f"{name}: the pitch names other work ({n})"
    return None


def fixed_problems(p: Pitches, ap: dict, never=()) -> list[str]:
    """about_me and the questions are in every mail: they must be right."""
    out = []
    if not re.search(r"\bpaid\b", p.about_me, re.I):
        out.append('about_me must say "paid"')
    mine, real = _year(p.about_me), _year(str((ap.get("education") or {}).get("status")))
    if mine is not None and mine != real:
        out.append("about_me's year does not match education.status in profile.yaml")
    if extra := check.numbers(p.about_me) - check.numbers(" ".join(check.flatten(ap))):
        out.append(f"about_me has number {', '.join(sorted(extra))}, not in profile.yaml")
    if why := _common(p.about_me, "about_me", never):
        out.append(why)
    for q in p.questions:
        if not q.endswith("?"):
            out.append(f"question must end with ?: {q}")
        elif why := _common(q, "question", never):
            out.append(why)
    return out


def choose(best_project: str | None, fld, ap: dict, p: Pitches, never=()):
    """The first project or job (Scout's best, then the field's best_projects, then its other
    support) with a usable status AND a valid approved pitch. Returns (name, status, verb,
    pitch) or a reason string."""
    items = work_items(ap)
    order = [best_project] + fld.best_projects + fld.supported_by.projects \
        + fld.supported_by.experience
    seen, why = set(), []
    for name in order:
        if not name or name.lower() in seen:
            continue
        seen.add(name.lower())
        item = items.get(name.lower())
        if item is None:
            continue
        if status_verb(item["status"]) is None:
            why.append(f"{item['name']}: project status missing")
            continue
        text = find_pitch(p, item["name"])
        problem = pitch_problem(item["name"], text, item, ap, never)
        if problem:
            why.append(problem)
            continue
        status, verb = status_verb(item["status"])
        return item["name"], item["status"], verb, text
    if all("project status missing" in w for w in why):
        return "project status missing"
    return "no approved pitch: " + "; ".join(w for w in why
                                              if "project status missing" not in w)
