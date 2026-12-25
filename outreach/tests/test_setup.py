"""Phase 11 C2: a new person's first start, and "nothing is sent until setup is complete"."""

import json
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from fastapi.testclient import TestClient

from outreach import db, send, setup_check, setup_wizard
from outreach.config import ROOT, Settings, load_settings
from outreach.dashboard import app as dash
from outreach.log import LOCAL
from outreach.tests.fakes import LINK, FakeClient, FakeGmail, seed
from outreach.tests.test_dashboard import HOME, HX
from outreach.tests.test_send import MONDAY, RULES
from outreach.tests.test_settings import make_root

CLIENT = json.dumps({"installed": {"client_id": "x", "client_secret": "NOT-SHOWN"}}).encode()


def test_a_new_person_goes_from_nothing_to_ready(tmp_path):
    shutil.copy(ROOT / ".env.example", tmp_path / ".env.example")
    p = tmp_path / "private"
    fast = {"DB_PATH": str(tmp_path / "out" / "t.db"),
            "LOG_PATH": str(tmp_path / "out" / "log.jsonl"),
            "USAGE_DB_PATH": str(tmp_path / "out" / "u.db"),
            "GMAIL_CREDENTIALS_FILE": str(p / "cred.json"),
            "GMAIL_TOKEN_FILE": str(p / "token.json"),
            "GMAIL_READ_TOKEN_FILE": str(p / "read.json")}
    started = []

    def get():
        return load_settings(tmp_path / ".env", fast)

    def popen(args, **kw):
        started.append(args)
        return SimpleNamespace(poll=lambda: None)
    field = {"id": "web", "name": "Web apps", "company_types": ["startups"],
             "search_words": ["web company"], "website_keywords": ["react"],
             "strong_match": "builds web apps", "contact_roles": ["CTO"],
             "best_projects": ["Bus Times"], "supported_by": {
                 "skills": ["Python"], "projects": ["Bus Times"], "experience": []},
             "mail_angle": "x", "demo_offer": "x", "resume_link": "TODO"}
    ai = FakeClient({"version": 1, "fields": [field]})
    app = dash.create_app(get, tmp_path, clock=lambda: datetime.now(LOCAL), popen=popen,
                          check_link=lambda url: None, ai_factory=lambda s, c: ai)
    web = TestClient(app, base_url=HOME)

    def post(url, **form):
        r = web.post(url, headers=HX, data=form)
        assert r.status_code == 200 and "Not saved" not in r.text, r.text
        return r

    def base(url, n=0):
        return re.findall(r'name="base" value="([^"]+)"', web.get(url).text)[n]

    assert str(web.get("/").url).endswith("/setup")                 # the first start goes to Setup
    assert "Make my files" in web.get("/setup").text
    post("/setup/files")
    assert (tmp_path / ".env").exists() and get().mode == "dry-run"
    assert list(setup_check.missing(get(), tmp_path)) == [k for k, _ in setup_check.STEPS]
    assert str(tmp_path) not in web.get("/setup").text              # no folder paths in a message
    post("/settings/ai", base=base("/settings/ai"), LLM_PROVIDER="groq", SCOUT_PROVIDER="groq",
         WRITER_PROVIDER="groq", CHECKER_PROVIDER="groq", GROQ_API_KEY="gsk_INVENTEDINVENTED1")
    post("/settings/profile", base=base("/settings/profile"), name="Ravi Test",
         email="ravi@example.com", skills="Python")
    post("/settings/item/projects", base=base("/settings/projects"), name="Bus Times",
         details="Shows when the next bus comes.", status="finished")
    shown = post("/setup/strategy").text                            # G20: shown first, not saved
    assert "Web apps" in shown and "web company" in shown and not (p / "strategy.yaml").exists()
    post("/setup/strategy/save")
    assert (p / "strategy.yaml").exists()
    assert "Ravi" not in ai.all_text() and "ravi@" not in ai.all_text()     # allowed profile only
    post("/setup/link", resume_link=LINK)
    post("/settings/pitch", base=base("/settings/pitches"), item="Bus Times",
         text="I built Bus Times, which shows when the next bus comes.")
    post("/settings/about", base=base("/settings/pitches"),
         about_me="I'm a student looking for a paid internship.", q1="Could we talk for 15 minutes?")
    post("/settings/cities", base=base("/settings/targets"), REGION="Pune")
    assert list(setup_check.missing(get(), tmp_path)) == ["gmail"]

    r = web.post("/setup/client", headers=HX, files={"file": ("a.json", b'{"web": {}}')})
    assert "type Desktop app" in r.text and not (p / "cred.json").exists()
    web.post("/setup/client", headers=HX, files={"file": ("../../x.json", CLIENT)})
    assert (p / "cred.json").read_bytes() == CLIENT
    page = web.post("/setup/login/send", headers=HX).text
    assert "Google opened in your browser" in page and "NOT-SHOWN" not in page
    web.post("/setup/login/read", headers=HX)                       # one login at a time
    assert started == [[sys.executable, "-m", "outreach.send", "--login"]]
    assert web.post("/setup/login/other", headers=HX).status_code == 404
    (p / "token.json").write_text("{}", encoding="utf-8")
    app.state.login = None                          # a login that is there may be expired: B9
    assert "Log in again for sending" in web.get("/setup/gmail").text
    assert setup_check.missing(get(), tmp_path) == {}
    assert "Everything is ready" in web.get("/setup").text and "Setup is not complete" not in web.get("/").text


def test_the_first_files_never_replace_anything(tmp_path):
    (tmp_path / "private").mkdir()
    (tmp_path / "private" / "profile.yaml").write_text("name: Mine\n", encoding="utf-8")
    assert setup_wizard.create_files(tmp_path) == ["private/pitches.yaml", "private/contacted.csv"]
    assert (tmp_path / "private" / "profile.yaml").read_text(encoding="utf-8") == "name: Mine\n"
    assert setup_wizard.create_files(tmp_path) == []
    for text in (setup_wizard.PROFILE, setup_wizard.PITCHES):
        assert isinstance(yaml.safe_load(text), dict)
    path = tmp_path / "c.json"
    setup_wizard.save_client(CLIENT, path)
    with pytest.raises(setup_wizard.Refused, match="already there"):
        setup_wizard.save_client(b"{}", path)
    for bad in (b"[]", b"no json", b'{"installed": null}'):
        with pytest.raises(setup_wizard.Refused, match="Desktop app"):
            setup_wizard.save_client(bad, tmp_path / "d.json")


# ---------------------------------------------------------------- nothing real before setup is complete

@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "t.db")
    db.init_db(c)
    return c


def go(conn, tmp_path, mode="review", **kw):
    gmail = FakeGmail()
    rep = send.run(conn, lambda: Settings(mode=mode), gmail, rules=RULES, clock=lambda: MONDAY,
                   out_dir=tmp_path, version="v1", sleep=lambda s: None, rng=lambda a, b: 0,
                   sent_log=tmp_path / "log.csv", real_db=tmp_path / "t.db", **kw)
    return rep, gmail


def test_real_sending_needs_a_complete_setup(conn, tmp_path):
    seed(conn, status="approved")
    for kw, why in (({}, "not checked"), ({"setup": lambda: {"gmail": "not logged in yet"}},
                                          "not logged in yet")):
        rep, gmail = go(conn, tmp_path, **kw)
        assert gmail.calls == 0 and "setup is not complete" in rep.stopped and why in rep.stopped
    assert conn.execute("SELECT status FROM mails").fetchone()[0] == "approved"
    rep, gmail = go(conn, tmp_path, mode="dry-run")             # dry-run writes files, as before
    assert gmail.calls == 0 and len(rep.outbox) == 1
    rep, gmail = go(conn, tmp_path, setup=dict)
    assert len(gmail.sent) == 1


def test_the_real_command_gives_the_real_check():
    src = Path(send.__file__).read_text(encoding="utf-8")
    assert "setup=lambda: setup_check.missing(load_settings())" in src


@pytest.mark.parametrize("module, name", [("send", "outreach.gmail.connect"),
                                          ("inbox", "outreach.gmail_read.connect_read")])
def test_login_only_logs_in(tmp_path, monkeypatch, capsys, module, name):
    import importlib
    s = Settings(mode="review", db_path=tmp_path / "out" / "t.db", log_path=tmp_path / "l")
    monkeypatch.setattr("outreach.config.load_settings", lambda *a: s)
    calls = []
    monkeypatch.setattr(name, lambda settings, login=False: calls.append(login))
    importlib.import_module(f"outreach.{module}").main(["--login"])
    assert calls == ["again"] and "logged in" in capsys.readouterr().out
    assert not (tmp_path / "out" / "t.db").exists()             # no database, no mail


def test_the_mode_button_and_home_show_what_is_missing(tmp_path):
    root = make_root(tmp_path)
    (root / "private" / "token.json").unlink()
    app = dash.create_app(lambda: load_settings(root / ".env", {}), root)
    web = TestClient(app, base_url=HOME)
    assert "Setup is not complete: 1 step left" in web.get("/").text
    page = web.get("/settings/sending").text
    assert "Finish the setup first" in page and 'name="typed"' not in page
