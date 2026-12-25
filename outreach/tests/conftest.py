"""No test may touch the real Task Scheduler, the real Startup folder or start a real program
(only git, for the privacy tests)."""

import subprocess
from zoneinfo import ZoneInfo

import pytest
import tzlocal

# The clock of the computer (outreach.autosend): the same result in every country. The user's
# time zone is Asia/Kolkata by default.
tzlocal.get_localzone = lambda: ZoneInfo("Asia/Kolkata")


@pytest.fixture(autouse=True)
def no_real_programs(monkeypatch, tmp_path_factory):
    real = subprocess.Popen

    def refuse(*a, **kw):
        if a and isinstance(a[0], list) and a[0][0] == "git":
            return real(*a, **kw)
        raise AssertionError(f"a test tried to start a real program: {a}")
    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr("outreach.autosend._run", refuse)
    monkeypatch.setenv("APPDATA", str(tmp_path_factory.getbasetemp() / "appdata"))
