"""The Settings page's logic: forms -> private/*.yaml and .env. The dashboard only shows forms
and calls this file.

Every save builds the new files as text, checks all of them together with the real loaders,
backs the old ones up as one set in private/settings.backups/, and only then replaces them. A
save that breaks a rule changes nothing. Safety rules (proof for facts, approval, the 25-a-day
cap, the do-not-contact list, no second first mail) live in code: a form that sends any field
not listed here is refused. Backup sets can hold keys, so they never leave private/.
"""

import hashlib
import io
import json
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path

import yaml
from dotenv import dotenv_values

from outreach import check, db, personal, pitches, strategy
from outreach.config import NOT_UTF8, SEND_LIMITS, ConfigError, load_settings
from outreach.resume import _yaml

FILES = {"profile": "private/profile.yaml", "strategy": "private/strategy.yaml",
         "pitches": "private/pitches.yaml", "env": ".env"}
SETS = "private/settings.backups"


class Refused(Exception):
    """Nothing was saved. The text says why (shown to the user, never a key value)."""


# ---------------------------------------------------------------- forms: (name, label, kind)
# kinds: text, long, list (one per line), status, number

BASICS = [("name", "Name", "text"), ("location", "Where you live", "text"),
          ("linkedin", "LinkedIn link (https)", "text"), ("github", "GitHub link (https)", "text"),
          ("portfolio", "Portfolio link (https)", "text"),
          ("demo_video", "Demo video link (https)", "text"),
          ("target_roles", "Roles you want", "list"), ("goal", "Your goal", "text"),
          ("hours_per_week", "Hours a week", "text"), ("skills", "Skills", "list"),
          ("never_mention", "Phrases that may never be in a mail", "list")]
PRIVATE = [("email", "Email (never given to an AI)", "text"),
           ("phone", "Phone (never given to an AI)", "text")]
EDUCATION = [("degree", "Degree", "text"), ("college", "College (never given to an AI)", "text"),
             ("status", "Year or semester", "text"), ("cgpa", "CGPA (never given to an AI)", "number")]
PROJECT = [("name", "Name", "text"), ("short_name", "Short name for mails", "text"),
           ("details", "What it does", "long"), ("tools", "Tools", "list"),
           ("status", "Status", "status"), ("result", "Result you really reached", "long"),
           ("link", "Link (https)", "text"),
           ("target_not_achieved", "Goal not reached yet (never used in mails)", "long")]
JOB = [("company", "Company", "text"), ("role", "Role", "text"), ("facts", "What you did", "list"),
       ("tools", "Tools", "list"), ("status", "Status", "status")]
FIELD = [("name", "Name", "text"), ("company_types", "Kinds of company", "list"),
         ("search_words", "Search words for Google Maps", "list"),
         ("website_keywords", "Words on their websites", "list"),
         ("strong_match", "A company that fits very well", "long"),
         ("contact_roles", "Who to write to", "list"),
         ("best_projects", "Your best projects for it", "list"),
         ("skills", "Your skills behind it", "list"),
         ("projects", "Your projects behind it", "list"),
         ("experience", "Your jobs behind it", "list"),
         ("mail_angle", "What you can say", "long"), ("demo_offer", "What you offer", "text"),
         ("resume_link", "Resume link (https, opens without a login)", "text")]
_SUPPORT = ("skills", "projects", "experience")
ITEMS = {"projects": (PROJECT, "name"), "experience": (JOB, "company")}

PROVIDERS = ("anthropic", "groq", "lmstudio")
SENDING = {"DAILY_NEW_LIMIT", "TIME_ZONE", "SEND_START", "SEND_END", "FOLLOW_UPS", "SIGN_PHONE",
           "SIGN_LINKEDIN", "SIGN_GITHUB", "SIGN_PORTFOLIO"}
SWITCHES = {"FOLLOW_UPS", "SIGN_PHONE", "SIGN_LINKEDIN", "SIGN_GITHUB", "SIGN_PORTFOLIO", "REMOTE"}
KEYS = {"ANTHROPIC_API_KEY": "anthropic_api_key", "GROQ_API_KEY": "groq_api_key"}
AI = {"LLM_PROVIDER", "SCOUT_PROVIDER", "WRITER_PROVIDER", "CHECKER_PROVIDER", "STRATEGY_MODEL",
      "SCOUT_MODEL", "WRITER_MODEL", "CHECKER_MODEL", "LMSTUDIO_MODEL", *KEYS}
TARGETS = {"REGION", "REMOTE"}
LOCKED = [
    ("Proof for facts", "every fact about a company needs an exact quote and a link"),
    ("Your approval", "in review mode no mail goes without your yes"),
    ("25 mails a day", "the cap, and the slow start of 5, 10, then 15 a day"),
    ("Monday to Friday", f"and never outside {SEND_LIMITS[0]:%H:%M}-{SEND_LIMITS[1]:%H:%M} in your time zone"),
    ("Do-not-contact list", "do_not_contact in private/profile.yaml and private/contacted.csv"),
    ("One first mail per person", "and one follow-up, never after a reply or a no"),
    ("Stop on bounces", "sending pauses by itself above 5% bounces")]


# ---------------------------------------------------------------- reading

def path_of(root: Path, name: str) -> Path:
    return Path(root) / FILES[name]


def text_of(root: Path, name: str) -> str:
    p = path_of(root, name)
    try:
        return p.read_text(encoding="utf-8-sig") if p.exists() else ""
    except UnicodeDecodeError:
        raise Refused(NOT_UTF8.format(FILES[name])) from None


def digest(root: Path, name: str) -> str:
    """Goes into the form: a save is refused if the file changed since the page was opened."""
    p = path_of(root, name)
    return hashlib.sha256(p.read_bytes()).hexdigest()[:16] if p.exists() else "none"


def load(root: Path, name: str):
    """The YAML with its comments and order (ruamel), ready to change and dump()."""
    from ruamel.yaml.error import YAMLError
    try:
        return _yaml().load(text_of(root, name)) or _yaml().load("{}")
    except YAMLError:
        raise Refused(f"{FILES[name]} cannot be read: open it in your editor and look for a "
                      "typing mistake") from None


def dump(data) -> str:
    out = io.StringIO()
    _yaml().dump(data, out)
    return out.getvalue()


def env_values(root: Path) -> dict[str, str]:
    """The AI lines of .env for the form. Never a key."""
    raw = dotenv_values(stream=io.StringIO(text_of(root, "env")))
    return {k: raw.get(k) or "" for k in AI - set(KEYS)}


def split_status(status) -> tuple[str, str]:
    """"finished, 2025" -> ("finished", "2025"). ("", text) = a status mails cannot use."""
    s = "" if strategy._todo(status) else str(status).strip()
    for starts, key, _ in pitches.STATUSES:
        for w in starts:
            if s.lower().startswith(w):
                return key, s[len(w):].strip(" ,;")
    return "", s


def values(item, spec) -> dict:
    """What the form shows. A TODO is shown empty."""
    out = {}
    for name, _, kind in spec:
        v = (item or {}).get(name)
        if kind == "list":
            v = [v] if isinstance(v, str) else (v or [])
            out[name] = "\n".join(str(x) for x in v if not strategy._todo(x))
        elif kind == "status":
            out[name], out["status_note"] = split_status(v)
        else:
            out[name] = "" if strategy._todo(v) else str(v)
    return out


# ---------------------------------------------------------------- form -> item

def _only(form: dict, allowed: set[str]) -> None:
    if extra := sorted(set(form) - allowed - {"base", "item"}):
        raise Refused(f"{', '.join(extra)}: cannot be changed here (safety rules are set in code)")


def _names(spec) -> set[str]:
    return {n for n, _, _ in spec} | ({"status_note"} if any(k == "status" for *_, k in spec)
                                      else set())


def _clean(v: str) -> str:
    return " ".join(str(v).split())


def fill(item, spec, form: dict) -> list[str]:
    """Puts the form's values in the item; an unchanged value keeps its line and comment.
    An empty box is TODO if the line exists, else it stays out. Returns the names changed."""
    now, changed = values(item, spec), []
    for name, _, kind in spec:
        if name not in form:
            continue
        if kind == "list":
            new = [x for x in (_clean(x) for x in form[name].splitlines()) if x]
            if "\n".join(new) == "\n".join(_clean(x) for x in now[name].splitlines()):
                continue
            value = new
        elif kind == "status":
            key, note = form[name].strip(), _clean(form.get("status_note", ""))
            if key and key not in {k for _, k, _ in pitches.STATUSES}:
                raise Refused(f"unknown status: {key}")
            if not key and split_status(note)[0]:
                raise Refused("choose the status in the list, the note is only extra text")
            if (key, note) == (now[name], now["status_note"]):
                continue
            value = ", ".join(x for x in (key, note) if x) or "TODO"
        else:
            text = _clean(form[name])
            if text == _clean(now[name]):
                continue
            value = text or "TODO"
            if kind == "number" and text:
                try:
                    value = float(text)
                except ValueError:
                    raise Refused(f"{name} must be a number") from None
        if value in ("TODO", []) and name not in item:
            continue
        item[name] = value
        changed.append(name)
    return changed


# ---------------------------------------------------------------- .env

def set_env(text: str, new: dict[str, str]) -> str:
    """.env text with these values. Every other line stays as it is."""
    lines = text.splitlines()
    for key, value in new.items():
        if re.search(r"[\r\n\x00]", value):
            raise Refused(f"{key}: line breaks are not allowed")
        plain = re.fullmatch(r"[\w./:,@+=~-]*", value)
        if not plain and "'" in value:
            raise Refused(f"{key}: a ' is not allowed")
        line = f"{key}={value}" if plain else f"{key}='{value}'"
        mine = [i for i, x in enumerate(lines)
                if re.match(rf"\s*(?:export\s+)?{key}\s*=", x)]
        if mine:
            lines[mine[0]] = line
            for i in reversed(mine[1:]):
                del lines[i]
        else:
            lines.append(line)
    out = "\n".join(lines) + "\n"
    back = dotenv_values(stream=io.StringIO(out))
    for key, value in new.items():
        if (back.get(key) or "") != value:
            raise Refused(f"{key}: this value cannot be written to .env")
    return out


# ---------------------------------------------------------------- checks of all files together

def _https(label: str, v) -> None:
    if not strategy._todo(v) and not re.fullmatch(r"https://[^\s/]+\.[^\s/]+\S*", str(v).strip()):
        raise Refused(f"{label} must be one https:// link")


def check_profile(p) -> None:
    if not isinstance(p, dict) or strategy._todo(p.get("name")):
        raise Refused("the profile needs a name")
    for key in ("linkedin", "github", "portfolio", "demo_video"):
        _https(key, p.get(key))
    private = p.get("code_only") or {}
    if not strategy._todo(m := private.get("email")) and not re.fullmatch(
            r"[^@\s]+@[^@\s]+\.[^@\s]+", str(m)):
        raise Refused("the email does not look right")
    if not strategy._todo(ph := private.get("phone")) and not re.fullmatch(
            r"\+?[\d\s().-]{8,20}", str(ph)):
        raise Refused("the phone number does not look right")
    for section, (_, key) in ITEMS.items():
        seen = set()
        for it in p.get(section) or []:
            name = str((it or {}).get(key) or "").strip()
            if strategy._todo(name):
                raise Refused(f"an item in {section} has no {key}")
            if name.lower() in seen:
                raise Refused(f"two items in {section} have the name {name}")
            seen.add(name.lower())
            _https(f"{name}: link", it.get("link"))
    _no_private(p)


def _no_private(p: dict) -> None:
    """Contact details have their own boxes: inside any other text they are refused."""
    for section in (*ITEMS, "skills", "target_roles", "education"):
        items = p.get(section) or []
        for it in items if isinstance(items, list) else [items]:
            for k, v in (it.items() if isinstance(it, dict) else [("", it)]):
                if personal.strip(v) != v:
                    where = " ".join(str(x) for x in (
                        it.get((ITEMS.get(section) or ("", ""))[1]) if isinstance(it, dict) else None,
                        k) if x)
                    what = next((w for t in check.flatten(v) if (w := personal.found(t))),
                                "a phone number")
                    raise Refused(f"{section}: {where + ' has' if where else 'there is'} {what}. "
                                  "Take it out: contact details go only in About me")


def check_all(root: Path, new: dict[str, str]) -> list[str]:
    """All files as they would be after this save, through the real loaders. Raises Refused;
    returns notes (true problems this save did not cause, so they do not block it)."""
    now = {n: new.get(n, text_of(root, n)) for n in FILES}
    notes: list[str] = []
    try:
        data = {n: yaml.safe_load(now[n]) for n in ("profile", "strategy", "pitches")}
    except yaml.YAMLError as e:
        raise Refused(f"a file would not load any more ({type(e).__name__})") from None
    profile = data["profile"] or {}
    if "profile" in new:            # an unfinished profile must not block, say, saving a key
        check_profile(profile)
    if now["strategy"].strip():
        try:
            strategy.parse_strategy(data["strategy"], profile)
        except strategy.StrategyError as e:
            raise Refused(str(e)) from None
    with tempfile.TemporaryDirectory() as d:
        if "env" in new:
            try:
                (Path(d) / "env").write_text(now["env"], encoding="utf-8")
                load_settings(Path(d) / "env", {})
            except ConfigError as e:
                raise Refused(str(e).replace("Bad setting in .env:\n  ", "")) from None
        if now["pitches"].strip():
            try:
                (Path(d) / "p.yaml").write_text(now["pitches"], encoding="utf-8")
                pt = pitches.load_pitches(Path(d) / "p.yaml")
            except pitches.PitchError as e:
                raise Refused(str(e)) from None
            old = yaml.safe_load(text_of(root, "pitches")) or {}
            ap, never = check.norm_deep(strategy.allowed_profile(profile)), check.never_list(profile)
            fixed = pitches.fixed_problems(pt, ap, never)
            mine = any(data["pitches"].get(k) != old.get(k) for k in ("about_me", "questions"))
            if fixed and mine:
                raise Refused("; ".join(fixed))
            notes += fixed
            for it in pitches.work_items(ap).values():
                text = pitches.find_pitch(pt, it["name"])
                if strategy._todo(text):
                    continue
                if why := pitches.pitch_problem(it["name"], text, it, ap, never):
                    if text not in {check.norm(str(v)).strip()
                                    for v in (old.get("pitches") or {}).values()}:
                        raise Refused(why)
                    notes.append(why)
    return notes


# ---------------------------------------------------------------- save and undo

def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _sha(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def _means(name: str, text: str):
    """A new line break or quote style alone is not a change."""
    return text if name == "env" else yaml.safe_load(text)


def commit(root: Path, lock: Path, new: dict[str, str], now: datetime, what: str) -> list[str]:
    """Check everything, back up, replace. Returns the notes. Nothing changes if it raises."""
    new = {n: t for n, t in new.items() if _means(n, t) != _means(n, text_of(root, n))}
    if not new:
        raise Refused("nothing changed")
    if not db.acquire_lock(lock, now):
        raise Refused("a run is going: wait until it ends, or press Stop first")
    try:
        notes = check_all(root, new)
        base = Path(root) / SETS / f"{now:%Y%m%d-%H%M%S-%f}"
        base.mkdir(parents=True)
        old = {n: path_of(root, n).read_bytes() if path_of(root, n).exists() else None for n in new}
        for n, raw in old.items():
            if raw is not None:
                (base / n).write_bytes(raw)
        data = {n: t.encode("utf-8") for n, t in new.items()}
        (base / "set.json").write_text(json.dumps(
            {"what": what, "files": {n: hashlib.sha256(d).hexdigest() for n, d in data.items()}}),
            encoding="utf-8")
        _replace(root, data, old)
        return notes
    finally:
        db.unlock(lock)


def _replace(root: Path, data: dict, old: dict) -> None:
    """All files or none. None as data = the file did not exist: take it away again."""
    done = []
    try:
        for n, d in data.items():
            done.append(n)
            path_of(root, n).unlink(missing_ok=True) if d is None else _write(path_of(root, n), d)
    except OSError as e:
        for n in done:
            if old[n] is not None:
                _write(path_of(root, n), old[n])
            else:
                path_of(root, n).unlink(missing_ok=True)
        raise Refused(f"nothing saved: a file is open in another program ({type(e).__name__})"
                      ) from None


def last_set(root: Path) -> tuple[Path, dict] | None:
    base = Path(root) / SETS
    for d in sorted((x for x in base.glob("*") if x.is_dir()), reverse=True) if base.is_dir() else []:
        if (d / "set.json").exists() and not (d / "undone").exists():
            return d, json.loads((d / "set.json").read_text(encoding="utf-8"))
    return None


def _mode(env: bytes | None) -> str:
    raw = dotenv_values(stream=io.StringIO((env or b"").decode("utf-8-sig")))
    return (raw.get("MODE") or "").strip() or "dry-run"


def undo(root: Path, lock: Path, now: datetime) -> str:
    """Puts back the files of the newest save. Refused if one of them changed after it."""
    found = last_set(root)
    if found is None:
        raise Refused("nothing to undo")
    folder, info = found
    if not db.acquire_lock(lock, now):
        raise Refused("a run is going: wait until it ends, or press Stop first")
    try:
        for n, sha in info["files"].items():
            if _sha(path_of(root, n)) != sha:
                raise Refused(f"{FILES[n]} was changed after that save: Undo would lose the newer "
                              f"change. The old copy is in {SETS}/{folder.name}")
        data = {n: (folder / n).read_bytes() if (folder / n).exists() else None
                for n in info["files"]}
        if "env" in data and _mode(path_of(root, "env").read_bytes()) == "dry-run" \
                and _mode(data["env"]) != "dry-run":
            raise Refused("this would switch real sending back on: use the MODE button in Sending")
        _replace(root, data, {n: path_of(root, n).read_bytes() for n in info["files"]})
        (folder / "undone").write_text("", encoding="utf-8")
        return info["what"]
    finally:
        db.unlock(lock)


# ---------------------------------------------------------------- one function per form:
# (root, form) -> {file: new text}. commit() checks and writes.

def _base(root: Path, form: dict, *names: str) -> None:
    want = ".".join(digest(root, n) for n in names)
    if form.get("base") != want:
        raise Refused("the file changed since you opened this page: reload it and try again")


def base_of(root: Path, *names: str) -> str:
    return ".".join(digest(root, n) for n in names)


def edit_basics(root: Path, form: dict) -> dict[str, str]:
    spec = BASICS + PRIVATE + [(f"education_{n}", lab, k) for n, lab, k in EDUCATION]
    _only(form, _names(spec))
    _base(root, form, "profile")
    data = load(root, "profile")
    fill(data, BASICS, form)
    for key, sub in (("code_only", PRIVATE), ("education", EDUCATION)):
        part = {n: form[k] for n, _, _ in sub
                if (k := n if key == "code_only" else f"education_{n}") in form}
        if key not in data or data[key] is None:
            if not any(v.strip() for v in part.values()):
                continue
            data[key] = {}
        fill(data[key], sub, part)
    return {"profile": dump(data)}


def _find(items, key: str, name: str) -> int | None:
    return next((i for i, x in enumerate(items or [])
                 if str(x.get(key)).strip().lower() == name.strip().lower()), None)


def _pitch_key(data, name: str) -> str | None:
    want = {name.strip().lower(), name.split("(")[0].strip().lower()}
    return next((k for k in data.get("pitches") or {} if str(k).strip().lower() in want), None)


def edit_item(root: Path, section: str, form: dict) -> dict[str, str]:
    """Add or change one project or job. A new name is changed in the strategy and pitches too."""
    spec, key = ITEMS[section]
    _only(form, _names(spec))
    _base(root, form, "profile", "strategy", "pitches")
    data, old = load(root, "profile"), form.get("item", "").strip()
    new_name = _clean(form.get(key, ""))
    if not new_name:
        raise Refused(f"write the {key} first")
    if not data.get(section):
        data[section] = []
    if not old:
        item = {key: new_name}
        fill(item, spec, form)
        item.setdefault("status", "TODO")
        data[section].append(item)
        return {"profile": dump(data)}
    i = _find(data[section], key, old)
    if i is None:
        raise Refused(f"{old} is not in the profile any more: reload the page")
    fill(data[section][i], spec, form)
    out = {"profile": dump(data)}
    if new_name != old:
        out |= _renamed(root, section, old, new_name)
    return out


def _renamed(root: Path, section: str, old: str, new: str) -> dict[str, str]:
    out = {}
    if text_of(root, "strategy").strip():
        st, hit = load(root, "strategy"), False
        for f in st.get("fields") or []:
            for names in (f.get("best_projects"), (f.get("supported_by") or {}).get(section)):
                for i, n in enumerate(names or []):
                    if str(n).strip().lower() == old.lower():
                        names[i], hit = new, True
        if hit:
            out["strategy"] = dump(st)
    if text_of(root, "pitches").strip():
        pt = load(root, "pitches")
        if (k := _pitch_key(pt, old)) is not None:
            at = list(pt["pitches"]).index(k)
            pt["pitches"].insert(at, new, pt["pitches"].pop(k))
            out["pitches"] = dump(pt)
    return out


def remove_item(root: Path, section: str, form: dict) -> dict[str, str]:
    """Take one project or job away, with its pitch. Refused (by check_all) while a target
    field still uses it."""
    _only(form, set())
    _base(root, form, "profile", "strategy", "pitches")
    data, name = load(root, "profile"), form.get("item", "")
    i = _find(data.get(section), ITEMS[section][1], name)
    if i is None:
        raise Refused(f"{name} is not in the profile any more: reload the page")
    del data[section][i]
    out = {"profile": dump(data)}
    if text_of(root, "pitches").strip():
        pt = load(root, "pitches")
        if (k := _pitch_key(pt, name)) is not None:
            del pt["pitches"][k]
            out["pitches"] = dump(pt)
    return out


def pitch_state(root: Path, name: str, text: str) -> str | None:
    """The live check: None = this pitch may be used, else why not. Saves nothing."""
    profile = yaml.safe_load(text_of(root, "profile")) or {}
    ap = check.norm_deep(strategy.allowed_profile(profile))
    item = pitches.work_items(ap).get(name.strip().lower())
    if item is None:
        return f"{name} is not in your profile"
    return pitches.pitch_problem(item["name"], check.norm(_clean(text)) or "TODO", item, ap,
                                 check.never_list(profile))


def edit_pitch(root: Path, form: dict) -> dict[str, str]:
    _only(form, {"text"})
    _base(root, form, "pitches")
    data, name, text = load(root, "pitches"), form.get("item", ""), _clean(form.get("text", ""))
    if text and (why := pitch_state(root, name, text)):
        raise Refused(why)
    if not data.get("pitches"):
        data["pitches"] = {}
    key = _pitch_key(data, name) or name
    if str(data["pitches"].get(key) or "TODO") != (text or "TODO"):
        data["pitches"][key] = text or "TODO"
    data.setdefault("about_me", "TODO")
    data.setdefault("questions", ["TODO"])
    return {"pitches": dump(data)}


def edit_about(root: Path, form: dict) -> dict[str, str]:
    _only(form, {"about_me", "q1", "q2", "q3"})
    _base(root, form, "pitches")
    data = load(root, "pitches")
    if not data.get("pitches"):
        data["pitches"] = {}
    about = _clean(form.get("about_me", ""))
    qs = [q for q in (_clean(form.get(f"q{i}", "")) for i in (1, 2, 3)) if q]
    if not about or not qs:
        raise Refused("write the about-me line and at least one question")
    if data.get("about_me") != about:
        data["about_me"] = about
    if list(data.get("questions") or []) != qs:
        data["questions"] = qs
    return {"pitches": dump(data)}


def field_values(f: dict) -> dict:
    return values({**f, **(f.get("supported_by") or {})}, FIELD)


def edit_field(root: Path, form: dict, check_link=strategy.check_link) -> dict[str, str]:
    """Add or change one target field. A new resume link must open without a login."""
    _only(form, _names(FIELD))
    _base(root, form, "strategy", "profile")
    data, old = load(root, "strategy"), form.get("item", "").strip()
    if not data.get("fields"):
        data["version"], data["fields"] = data.get("version", 1), []
    name = _clean(form.get("name", ""))
    if not name:
        raise Refused("write the name of the field first")
    if old:
        i = _find(data["fields"], "id", old)
        if i is None:
            raise Refused(f"{old} is not in your target fields any more: reload the page")
        f = data["fields"][i]
    else:
        fid = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
        if not re.match(r"[a-z]", fid):
            raise Refused("the name must start with a letter")
        f = {"id": fid, **{n: [] if k == "list" else "TODO" for n, _, k in FIELD
                           if n not in _SUPPORT},
             "supported_by": {"skills": [], "projects": [], "experience": []}}
        data["fields"].append(f)
    changed = fill(f, [x for x in FIELD if x[0] not in _SUPPORT], form)
    if f.get("supported_by") is None:
        f["supported_by"] = {}
    fill(f["supported_by"], [x for x in FIELD if x[0] in _SUPPORT], form)
    sup = f["supported_by"]
    if empty := [lab for n, lab, k in FIELD if k == "list" and n not in ("projects", "experience")
                 and not (sup if n in _SUPPORT else f).get(n)] + (
            [] if sup.get("projects") or sup.get("experience") else ["Your projects or jobs behind it"]):
        raise Refused("write at least one line in: " + ", ".join(empty))
    if "resume_link" in changed and not strategy._todo(f["resume_link"]):
        try:
            check_link(f["resume_link"])
        except strategy.StrategyError as e:
            raise Refused(str(e)) from None
    return {"strategy": dump(data)}


def edit_all_links(root: Path, form: dict, check_link=strategy.check_link) -> dict[str, str]:
    """Setup: one resume link for every target field."""
    _only(form, {"resume_link"})
    data, url = load(root, "strategy"), str(form.get("resume_link", "")).strip()
    if not data.get("fields"):
        raise Refused("make your target fields first")
    try:
        check_link(url)
    except strategy.StrategyError as e:
        raise Refused(str(e)) from None
    for f in data["fields"]:
        f["resume_link"] = url
    return {"strategy": dump(data)}


def suggest_fields(root: Path, client, budget, model: str) -> dict[str, str]:
    """Setup: the AI suggests the first target fields from the allowed profile. Never over
    fields you already have."""
    if text_of(root, "strategy").strip():
        raise Refused("you already have target fields: change them in Settings, Targets")
    try:
        new = strategy.suggest(client, yaml.safe_load(text_of(root, "profile")) or {}, None,
                               budget, model)
    except db.Stop as e:
        raise Refused(f"the AI stopped: {e}") from None
    if new is None:
        raise Refused("the AI gave no fields that pass the checks. Add skills and project "
                      "details to your profile, then try again")
    return {"strategy": strategy.render(new)}


def remove_field(root: Path, form: dict) -> dict[str, str]:
    _only(form, set())
    _base(root, form, "strategy", "profile")
    data = load(root, "strategy")
    i = _find(data.get("fields"), "id", form.get("item", ""))
    if i is None:
        raise Refused("this field is not there any more: reload the page")
    del data["fields"][i]
    return {"strategy": dump(data)}


def edit_env(root: Path, form: dict, allowed: set[str]) -> dict[str, str]:
    """Cities, sending or AI values. An empty key box keeps the key. No value is ever put in an
    error text."""
    _only(form, allowed)
    _base(root, form, "env")
    new = {k: _clean(v) for k, v in form.items() if k in allowed and k not in KEYS}
    for k in SWITCHES & allowed:                    # an unticked box is not in the form
        new[k] = "true" if form.get(k) else "false"
    if "REGION" in allowed:
        cities = [c for c in (_clean(c) for c in re.split(r"[,\n]", form.get("REGION", ""))) if c]
        if not cities:
            raise Refused("write at least one city")
        new["REGION"] = ",".join(cities)
    for k in KEYS:
        if k in allowed and (v := str(form.get(k) or "").strip()):
            if not re.fullmatch(r"[\w.-]{16,300}", v):
                raise Refused(f"{k}: this does not look like a key")
            new[k] = v
    if "LLM_PROVIDER" in allowed:
        _models_fit(new)
    return {"env": set_env(text_of(root, "env"), new)}


def switch(root: Path, key: str, on: bool) -> None:
    """One on/off line in .env, at once: also while a run is going, so "off" always works."""
    _write(path_of(root, "env"), set_env(text_of(root, "env"), {key: "true" if on else "false"}
                                         ).encode("utf-8"))


def _models_fit(new: dict[str, str]) -> None:
    for agent in ("STRATEGY", "SCOUT", "WRITER", "CHECKER"):
        prov = new.get("LLM_PROVIDER" if agent == "STRATEGY" else f"{agent}_PROVIDER") \
            or new.get("LLM_PROVIDER")
        model = new.get(f"{agent}_MODEL")
        if model and prov in ("anthropic", "groq") \
                and model.startswith("claude") != (prov == "anthropic"):
            raise Refused(f"{agent.title()}: the model {model} is not from {prov}. Leave the box "
                          "empty to use the usual model")


def edit_mode(root: Path, form: dict, missing: dict[str, str]) -> dict[str, str]:
    """dry-run <-> review, after setup, with the mode typed by hand. semi and auto are only in
    .env (approve.mode_problem guards them too)."""
    _only(form, {"to", "typed"})
    to = form.get("to", "")
    if to not in ("dry-run", "review"):
        raise Refused("only dry-run and review can be chosen here")
    if form.get("typed", "").strip().lower() != to:
        raise Refused(f"type {to} in the box to confirm")
    if to == "review" and missing:
        raise Refused("finish the setup first: " + "; ".join(missing.values()))
    return {"env": set_env(text_of(root, "env"), {"MODE": to})}
