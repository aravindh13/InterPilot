"""Makes a clean copy of the program that you can publish. It publishes nothing.

    python scripts/export_public.py D:/InternPilot-public

Copies the tracked files as they are now, without git history and without the personal documents
(docs/, CLAUDE.md, PLAN.md). First it searches them for keys, your real values, your name and
your projects. If anything is found, nothing is copied and the files are named.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from outreach import privacy  # noqa: E402
from outreach.config import ROOT  # noqa: E402

LEFT_OUT = ("docs/", "CLAUDE.md", "PLAN.md")


def personal_words(root: Path) -> list[str]:
    """Your name, and the names of your projects, jobs and college."""
    p = privacy._yaml(root / "private" / "profile.yaml")
    names = [p.get("name"), (p.get("education") or {}).get("college")]
    for sec, key in (("projects", "name"), ("experience", "company")):
        for it in p.get(sec) or []:
            names += [it.get(key), str(it.get(key) or "").split("(")[0], it.get("short_name")]
    return sorted({str(n).strip() for n in names if n and len(str(n).strip()) >= 4
                   and not privacy._TODO.fullmatch(str(n))})


def export(root: Path, target: Path) -> list[str]:
    """Returns the problems. Empty = the copy is ready in target."""
    root, target = Path(root).resolve(), Path(target).resolve()
    if target.exists() or root in target.parents or target == root:
        raise SystemExit("choose a new folder outside this project")
    files = [(n, raw) for n, raw in privacy.tracked(root)
             if not n.startswith(LEFT_OUT[0]) and n not in LEFT_OUT]
    found = privacy.problems(files, privacy.real_values(root), personal_words(root))
    if found:
        return found                    # checked before the copy: nothing is written
    for name, raw in files:
        (target / name).parent.mkdir(parents=True, exist_ok=True)
        (target / name).write_bytes(raw)
    return []


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    bad = export(ROOT, Path(sys.argv[1]))
    for line in bad:
        print(f"PRIVATE  {line}")
    print("nothing was copied" if bad else f"ready: {sys.argv[1]} (no git history; nothing was published)")
    sys.exit(1 if bad else 0)
