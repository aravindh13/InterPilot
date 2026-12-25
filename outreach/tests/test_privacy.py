"""Phase 11 C4: no private file, key or real value can be committed."""

import re
import subprocess
import sys
from pathlib import Path

import pytest

from outreach import privacy
from outreach.config import ROOT

sys.path.insert(0, str(ROOT / "scripts"))
import export_public  # noqa: E402

KEY = "gsk_" + "aB3" * 16
needs_git = pytest.mark.skipif(not (ROOT / ".git").exists(), reason="not a git folder")
PROFILE = """\
name: Ravi Test
code_only: {email: ravi.test@example.com, phone: "+91 98765 00000"}
linkedin: https://www.linkedin.com/in/ravi-test
github: TODO
projects: [{name: Night Bus Map, short_name: TODO}]
"""


def git(root, *a):
    return subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *a],
                          capture_output=True, text=True)


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    (root / "private").mkdir(parents=True)
    git(root, "init", "-q")
    (root / "private" / "profile.yaml").write_text(PROFILE, encoding="utf-8")
    (root / ".env").write_text("GROQ_API_KEY=my-own-odd-key-123\nMODE=review\n", encoding="utf-8")
    (root / "app.py").write_text("print('hello')\n", encoding="utf-8")
    (root / "docs").mkdir()
    (root / "docs" / "me.md").write_text("Ravi Test wrote this\n", encoding="utf-8")
    git(root, "add", "app.py", "docs")
    return root


def scan(root, **kw):
    return privacy.problems(privacy.tracked(root, **kw), privacy.real_values(root))


@needs_git
def test_nothing_private_is_tracked_in_this_repo():
    """On your computer this also looks for your real email, phone, links and keys."""
    assert privacy.problems(privacy.tracked(ROOT), privacy.real_values(ROOT)) == []


@needs_git
@pytest.mark.parametrize("name", [
    ".env", ".env.local", "private/profile.yaml", "a/private/x.txt", "out/tracker.db", "x.db",
    "cv.pdf", "gmail_token.json", "my_credentials.json", "client_secret_1.json", "sent_log.csv",
    "contacted.csv", "send_task.log", "tools/gmaps.exe"])
def test_a_private_kind_of_file_is_refused_and_ignored(name):
    assert privacy.problems([(name, b"")], {}) == [f"{name}: a private kind of file"]
    if name not in ("contacted.csv",):          # only private/contacted.csv is real
        assert subprocess.run(["git", "-C", str(ROOT), "check-ignore", "-q", "--no-index", name]
                              ).returncode == 0, name


def test_normal_files_pass():
    for name in (".env.example", "outreach/config.py", "README.md", "outreach/google_login.py"):
        assert privacy.problems([(name, b"GROQ_API_KEY=\n")], {}) == []


@pytest.mark.parametrize("text, kind", [
    (f"key = '{KEY}'", "looks like a key"), ("mail RAVI.TEST@example.com", "your email"),
    ("call 98765-00000 now", "your phone"), ("x linkedin.com/in/ravi-test y", "your LinkedIn link"),
    ("k=my-own-odd-key-123", "GROQ_API_KEY")])
def test_real_values_are_found_and_never_printed(repo, text, kind):
    (repo / "app.py").write_text(text, encoding="utf-8")
    git(repo, "add", "app.py")
    for staged in (False, True):
        (found,) = scan(repo, staged=staged)
        assert found.startswith("app.py: ") and kind in found
        for secret in (KEY, "ravi", "98765", "odd-key"):
            assert secret not in found.lower()


def test_a_forced_add_is_caught_before_the_commit(repo):
    (repo / ".gitignore").write_text("private/\n.env\n", encoding="utf-8")
    git(repo, "add", "-f", "private/profile.yaml", ".env")
    found = scan(repo, staged=True)
    assert {x.split(":")[0] for x in found} == {"private/profile.yaml", ".env"}


def test_the_hook_runs_the_scan_on_what_is_staged():
    hook = (ROOT / ".githooks" / "pre-commit").read_bytes()
    assert b"-m outreach.privacy --staged" in hook and b"\r" not in hook


# ---------------------------------------------------------------- the clean public copy

def test_the_public_copy_has_no_history_and_no_personal_files(repo, tmp_path):
    target = tmp_path / "public"
    assert export_public.export(repo, target) == []
    assert sorted(p.name for p in target.rglob("*")) == ["app.py"]


@pytest.mark.parametrize("text", ["by Ravi Test", "about the night bus map project"])
def test_the_public_copy_stops_on_your_name_or_a_project(repo, tmp_path, text):
    (repo / "app.py").write_text(text, encoding="utf-8")
    assert export_public.export(repo, tmp_path / "public") == [
        "app.py: your name or one of your projects"]
    assert not (tmp_path / "public").exists()


def test_the_public_copy_goes_to_a_new_folder_outside(repo, tmp_path):
    for bad in (repo / "public", repo, tmp_path):
        with pytest.raises(SystemExit):
            export_public.export(repo, bad)


@needs_git
def test_no_name_is_fixed_in_the_code():
    """Names come from the profile. This looks for the words of the real profile, if there is one."""
    words = export_public.personal_words(ROOT)
    files = [(n, raw) for n, raw in privacy.tracked(ROOT)
             if re.match(r"outreach/|samples/|scripts/|README|start\.bat", n)]
    assert files and privacy.problems(files, {}, words) == []
    assert Path(ROOT / "start.bat").exists()


@pytest.mark.parametrize("how", ["utf-16", "utf-16-le", "utf-16-be"])
def test_a_utf_16_file_is_read_too(how):                                            # B29
    text = "mail me: asha.real@mail.example".encode(how)
    assert privacy.problems([("notes.txt", text)], {"your email": "asha.real@mail.example"})
