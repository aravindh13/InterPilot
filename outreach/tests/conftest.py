"""No test may touch the real Task Scheduler, the real Startup folder or start a real program."""

import subprocess

import pytest


@pytest.fixture(autouse=True)
def no_real_programs(monkeypatch, tmp_path_factory):
    def refuse(*a, **kw):
        raise AssertionError(f"a test tried to start a real program: {a}")
    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr("outreach.autosend._run", refuse)
    monkeypatch.setenv("APPDATA", str(tmp_path_factory.getbasetemp() / "appdata"))
