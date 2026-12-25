"""What the Setup page can do: make the first files, save the Google client file, start a Gmail
login, suggest target fields. What is still missing is worked out in setup_check.py.

A login runs `outreach.send --login` or `outreach.inbox --login` as its own program. Both only
log in: the dashboard never holds a Gmail client.
"""

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

PROFILE = """\
# The only source of facts about you. TODO = not known yet: mails never use it.
name: TODO
location: TODO
code_only:            # never given to any AI
  email: TODO
  phone: TODO
github: TODO
linkedin: TODO
portfolio: TODO
target_roles: []
goal: paid internship, 15-minute call
experience: []
projects: []
skills: []
education:
  degree: TODO
  college: TODO
  status: TODO
do_not_contact: []    # companies that must never get a mail: one "- Name" per line
never_mention: []     # phrases that may never be in a mail
"""
PITCHES = """\
# Fixed text about you, used word for word. The AI never writes or changes it.
pitches: {}
about_me: TODO
questions:
  - Could I show you my work in a 15-minute call?
  - Would a 15-minute call this week work?
  - Are you open to a short call about this?
"""
CONTACTED = "company,domain,contact,channel,date\n"
LOGINS = {"send": "outreach.send", "read": "outreach.inbox"}


class Refused(Exception):
    pass


def create_files(root: Path) -> list[str]:
    """The first files, only where none exists: nothing is ever overwritten (mode x)."""
    root, made = Path(root), []
    (root / "private").mkdir(exist_ok=True)
    for name, text in (("private/profile.yaml", PROFILE), ("private/pitches.yaml", PITCHES),
                       ("private/contacted.csv", CONTACTED)):
        try:
            with open(root / name, "x", encoding="utf-8", newline="\n") as f:
                f.write(text)
            made.append(name)
        except FileExistsError:
            pass
    if not (root / ".env").exists() and (root / ".env.example").exists():
        shutil.copyfile(root / ".env.example", root / ".env")
        made.append(".env")
    return made


def save_client(data: bytes, path: Path) -> None:
    """The client file from Google Cloud. An existing one is kept."""
    if Path(path).exists():
        raise Refused(f"{Path(path).name} is already there")
    try:
        d = json.loads(data)
    except ValueError:
        d = None
    if not isinstance(d, dict) or "installed" not in d or "client_id" not in (d["installed"] or {}):
        raise Refused("this is not the right file: make an OAuth client of the type Desktop app "
                      "and download its JSON")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(path).with_suffix(".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def start_login(kind: str, root: Path, popen: Callable | None = None):
    """Opens the Google page in the browser (a separate program; it ends by itself)."""
    return (popen or subprocess.Popen)(
        [sys.executable, "-m", LOGINS[kind], "--login"], cwd=root, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
