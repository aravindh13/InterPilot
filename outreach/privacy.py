"""Is anything private about to be committed? Looks through every file git knows.

    python -m outreach.privacy            # all tracked files
    python -m outreach.privacy --staged   # what the next commit adds (the pre-commit hook)

Three checks: files that must never be in git (private/, .env, databases, tokens, PDFs), text that
looks like a key, and your own real values from .env and private/ (email, phone, links, keys). It
names the file and the kind of value, never the value.
"""

import argparse
import re
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path

import yaml
from dotenv import dotenv_values

from outreach.config import KEY_FIELDS, ROOT

# career-ops and maps-scraper: other projects in the author's folder, kept out of git the same way.
PRIVATE_PATH = re.compile(
    r"(^|/)(private|out|\.venv|tools|career-ops|maps-scraper)/|(^|/)\.env(?!\.example$)(\.|$)|"
    r"\.(db|sqlite3?|pdf|log)$|(^|/)[^/]*(token|credentials|client_secret)[^/]*\.json$|"
    r"(^|/)(sent_log|contacted)\.csv$", re.I)
KEYS = re.compile(
    r"gsk_\w{40,}|sk-ant-[\w-]{60,}|AIza[\w-]{35}|GOCSPX-[\w-]{20,}|ya29\.[\w-]{30,}|"
    r"apify_api_\w{30,}|1//0[\w-]{30,}|gh[pousr]_\w{36,}|-----BEGIN [A-Z ]*PRIVATE KEY-----")
_TODO = re.compile(r"\s*(TODO.*)?", re.I | re.S)


def _yaml(path: Path) -> dict:
    try:
        d = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError, yaml.YAMLError):
        return {}


def real_values(root: Path) -> dict[str, str]:
    """{kind: value} of what must never be in a tracked file. Empty on a computer without them."""
    root, out = Path(root), {}
    env = dotenv_values(root / ".env") if (root / ".env").exists() else {}
    for k in KEY_FIELDS:
        out[k.upper()] = env.get(k.upper()) or ""
    p = _yaml(root / "private" / "profile.yaml")
    code_only = p.get("code_only") or {}
    out |= {"your email": code_only.get("email"), "your phone": code_only.get("phone"),
            "your LinkedIn link": p.get("linkedin"), "your GitHub link": p.get("github"),
            "your portfolio link": p.get("portfolio")}
    for i, f in enumerate(_yaml(root / "private" / "strategy.yaml").get("fields") or []):
        out[f"your resume link {i + 1}"] = f.get("resume_link")
    clean = {k: str(v).strip() for k, v in out.items() if v and not _TODO.fullmatch(str(v))}
    return {k: v for k, v in clean.items() if len(v) >= 8}


def _digits(text: str) -> str:
    return re.sub(r"(?<=\d)[ ().-]+(?=\d)", "", text)


def problems(files: Iterable[tuple[str, bytes]], values: dict[str, str],
             words: Iterable[str] = ()) -> list[str]:
    """files: (path, content). words: more words that must not appear (the public copy uses this
    for your name and projects)."""
    out = []
    link = {k: re.sub(r"^https?://(www\.)?", "", v).rstrip("/").lower() for k, v in values.items()
            if "link" in k}
    for path, raw in files:
        if PRIVATE_PATH.search(path.replace("\\", "/")):
            out.append(f"{path}: a private kind of file")
            continue
        # ponytail: without its zero bytes a UTF-16 file reads as plain English text; values in
        # other alphabets are not found in such a file
        text = raw.replace(b"\0", b"").decode("utf-8", errors="ignore")
        low, digits = text.lower(), None
        if KEYS.search(text):
            out.append(f"{path}: something that looks like a key")
        for kind, v in values.items():
            if kind == "your phone":
                digits = digits if digits is not None else _digits(text)
                hit = re.sub(r"\D", "", v)[-10:] in digits
            else:
                hit = link.get(kind, v.lower()) in low
            if hit:
                out.append(f"{path}: {kind}")
        if any(re.search(rf"(?<!\w){re.escape(w.lower())}(?!\w)", low) for w in words):
            out.append(f"{path}: your name or one of your projects")
    return out


def _git(root: Path, *args: str) -> bytes:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=True).stdout


def tracked(root: Path, staged: bool = False) -> list[tuple[str, bytes]]:
    if staged:
        names = _git(root, "diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z")
        return [(n, _git(root, "show", f":{n}")) for n in names.decode().split("\0") if n]
    names = _git(root, "ls-files", "-z").decode().split("\0")
    return [(n, (Path(root) / n).read_bytes()) for n in names if n and (Path(root) / n).is_file()]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m outreach.privacy")
    p.add_argument("--staged", action="store_true", help="only what the next commit adds")
    args = p.parse_args(argv)
    found = problems(tracked(ROOT, args.staged), real_values(ROOT))
    for line in found:
        print(f"PRIVATE  {line}")
    print(f"{len(found)} problems: nothing was committed" if found and args.staged
          else f"{len(found)} problems" if found else "nothing private found")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
