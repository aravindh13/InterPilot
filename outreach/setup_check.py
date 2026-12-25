"""What is still missing before real mails may go. Worked out from the real files every time:
there is no "setup done" flag that could be wrong. Reads only; no network, no AI."""

from pathlib import Path

import yaml

from outreach import check, pitches
from outreach.config import ROOT, ConfigError, load_profile
from outreach.strategy import StrategyError, _keep, _todo, allowed_profile, load_strategy

STEPS = (("profile", "Your profile"), ("ai", "AI keys"), ("gmail", "Gmail"),
         ("strategy", "Target fields"), ("resume_link", "Resume link"), ("pitches", "Pitches"),
         ("cities", "Cities"))
_KEYS = {"anthropic": "anthropic_api_key", "groq": "groq_api_key"}


def missing(settings, root: Path = ROOT) -> dict[str, str]:
    """{step: why it is not done}, in the order of STEPS. Empty = setup is complete."""
    private, out = Path(root) / "private", {}
    try:
        profile = load_profile(private / "profile.yaml")
        if not isinstance(profile, dict):
            raise ValueError("the file is not a list of fields")
    except (OSError, ValueError, yaml.YAMLError) as e:
        profile = {}
        out["profile"] = f"private/profile.yaml cannot be read ({type(e).__name__})"
    else:
        need = {"name": profile.get("name"),
                "email": (profile.get("code_only") or {}).get("email"),
                "skills": profile.get("skills") or None,
                "a project with details, or a job with what you did": next(
                    (x for key, what in (("projects", "details"), ("experience", "facts"))
                     for p in profile.get(key) or [] if isinstance(p, dict)
                     and (x := _keep(p.get(what)))), None)}
        if gone := [k for k, v in need.items() if _todo(v)]:
            out["profile"] = "missing: " + ", ".join(gone)
        elif not (private / "contacted.csv").exists():
            out["profile"] = "private/contacted.csv is missing (the list of companies already mailed)"

    used = {settings.llm_provider, settings.scout_provider, settings.writer_provider,
            settings.checker_provider}
    if gone := sorted(p for p in used if p in _KEYS and getattr(settings, _KEYS[p]) is None):
        out["ai"] = "no key for: " + ", ".join(gone)
    elif "lmstudio" in used and not settings.lmstudio_model.strip():
        out["ai"] = "LM Studio: write the id of its model in Settings, AI"
    if not Path(settings.gmail_credentials_file).exists():
        out["gmail"] = "the Google credentials file is missing"
    elif not Path(settings.gmail_token_file).exists():
        out["gmail"] = "not logged in yet"

    try:
        if not (private / "strategy.yaml").exists():
            raise StrategyError("no target fields yet")
        strategy = load_strategy(private / "strategy.yaml", profile)
        if gone := [f.name for f in strategy.fields if _todo(f.resume_link)]:
            out["resume_link"] = "no resume link for: " + ", ".join(gone)
    except (StrategyError, OSError, yaml.YAMLError) as e:
        out["strategy"] = str(e).splitlines()[0]
        out["resume_link"] = "needs the target fields first"

    try:
        pt = pitches.load_pitches(private / "pitches.yaml")
        ap, never = check.norm_deep(allowed_profile(profile)), check.never_list(profile)
        if bad := pitches.fixed_problems(pt, ap, never):
            out["pitches"] = "; ".join(bad)
        elif all(why := [pitches.pitch_problem(i["name"], pitches.find_pitch(pt, i["name"]), i, ap,
                                               never) for i in pitches.work_items(ap).values()]):
            out["pitches"] = "no project or job has a pitch that can be used. " + (
                "; ".join(why) or "Add a project or a job first")
    except (pitches.PitchError, OSError, yaml.YAMLError) as e:
        out["pitches"] = str(e).splitlines()[0]
    if not settings.region:
        out["cities"] = "no city chosen"
    return {k: out[k] for k, _ in STEPS if k in out}


def main() -> None:
    from outreach.config import load_settings
    try:
        gone = missing(load_settings())
    except ConfigError as e:
        print(f"stopped: {e}")
        return
    for key, label in STEPS:
        print(f"{'missing' if key in gone else 'done   '}  {label}"
              + (f": {gone[key]}" if key in gone else ""))


if __name__ == "__main__":
    main()
