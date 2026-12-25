"""Phase 11 B: the Settings page. A temporary folder with invented files; no network, no AI."""

import copy
import re
from datetime import datetime
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from outreach import db, send, setup_check
from outreach import settings_edit as edit
from outreach.config import ConfigError, Settings, load_settings
from outreach.dashboard import app as dash
from outreach.log import LOCAL
from outreach.strategy import StrategyError
from outreach.tests.fakes import BODY, LINK, seed
from outreach.tests.test_dashboard import HOME, HX
from outreach.tests.test_write import ML, PROFILE, field, make_pitches

NOW = datetime(2026, 12, 21, 10, 0, tzinfo=LOCAL)
KEY = "gsk_SECRETSECRETSECRET1234"
GH, LI = "https://github.com/asha-rao", "https://www.linkedin.com/in/asha-rao"


def make_root(tmp_path: Path) -> Path:
    """A finished setup with invented data."""
    p = tmp_path / "private"
    p.mkdir()
    prof = {**copy.deepcopy(PROFILE), "name": "Asha Rao", "github": GH, "linkedin": LI,
            "do_not_contact": ["VELQO"]}
    (p / "profile.yaml").write_text("# my facts\n" + yaml.safe_dump(prof, sort_keys=False),
                                    encoding="utf-8")
    fields = [field(resume_link=LINK), {**ML, "resume_link": LINK}]
    (p / "strategy.yaml").write_text("# my fields\n" + yaml.safe_dump(
        {"version": 1, "fields": fields}, sort_keys=False), encoding="utf-8")
    (p / "pitches.yaml").write_text("# my pitches\n" + yaml.safe_dump(
        make_pitches().model_dump(), sort_keys=False), encoding="utf-8")
    (p / "contacted.csv").write_text("company,domain,contact,channel,date\n", encoding="utf-8")
    for f in ("cred.json", "token.json"):
        (p / f).write_text("{}", encoding="utf-8")
    (tmp_path / ".env").write_text(
        "# my settings\nMODE=dry-run\nREGION=Chennai\nLLM_PROVIDER=groq\n"
        f"GROQ_API_KEY={KEY}\nDB_PATH={(tmp_path / 'out' / 't.db').as_posix()}\n"
        f"LOG_PATH={(tmp_path / 'out' / 'log.jsonl').as_posix()}\n"
        f"USAGE_DB_PATH={(tmp_path / 'out' / 'u.db').as_posix()}\n"
        f"GMAIL_CREDENTIALS_FILE={(p / 'cred.json').as_posix()}\n"
        f"GMAIL_TOKEN_FILE={(p / 'token.json').as_posix()}", encoding="utf-8")   # no last newline
    return tmp_path


class Web:
    def __init__(self, root):
        self.root = root
        self.links = []

        def check_link(url):
            self.links.append(url)
            if "login" in url:
                raise StrategyError("the link asks for a login")
        self.app = dash.create_app(lambda: load_settings(root / ".env", {}), root,
                                   clock=lambda: datetime.now(LOCAL), check_link=check_link)
        self.client = TestClient(self.app, base_url=HOME)
        self.conn = db.connect(root / "out" / "t.db")

    def get(self, url):
        return self.client.get(url)

    def post(self, url, **form):
        return self.client.post(url, headers=HX, data=form)

    def files(self):
        return {n: (self.root / f).read_bytes() for n, f in edit.FILES.items()}

    def base(self, *names):
        return edit.base_of(self.root, *names)

    def yaml(self, name):
        return yaml.safe_load((self.root / edit.FILES[name]).read_text(encoding="utf-8"))


@pytest.fixture
def web(tmp_path):
    return Web(make_root(tmp_path))


def saved(r):
    assert r.status_code == 200 and ("hx-redirect" in r.headers or "hx-refresh" in r.headers), r.text
    return True


def refused(web, before, r, why):
    assert r.status_code == 200 and why in r.text, r.text
    assert web.files() == before                    # byte for byte
    assert not (web.root / edit.SETS).exists() and not (web.root / "out" / "run.lock").exists()


THREE = ("profile", "strategy", "pitches")


# ---------------------------------------------------------------- pages

@pytest.mark.parametrize("tab", ["profile", "projects", "pitches", "targets", "sending", "ai"])
def test_every_tab_opens_and_never_shows_a_key(web, tab):
    r = web.get(f"/settings/{tab}")
    assert r.status_code == 200 and "Settings" in r.text and "cannot be read" not in r.text
    assert KEY not in r.text


def test_a_broken_or_missing_file_does_not_break_the_page(web):
    (web.root / "private" / "profile.yaml").write_text("a: [", encoding="utf-8")
    assert "cannot be read" in web.get("/settings/profile").text
    assert web.get("/settings/nothing").status_code == 404


# ---------------------------------------------------------------- profile, projects

def test_a_profile_save_keeps_comments_backs_up_and_can_be_undone(web):
    before = web.files()
    seed(web.conn, status="approved")
    assert saved(web.post("/settings/profile", base=web.base("profile"), name="Asha R. Rao",
                          skills="Python\nAI Agents\nRust"))
    text = (web.root / "private" / "profile.yaml").read_text(encoding="utf-8")
    assert text.startswith("# my facts") and web.yaml("profile")["name"] == "Asha R. Rao"
    assert web.yaml("profile")["skills"][-1] == "Rust"
    assert web.yaml("profile")["code_only"] == PROFILE["code_only"]       # not in the form: kept
    m = web.conn.execute("SELECT body, status FROM mails").fetchone()
    assert "Asha R. Rao" in m["body"] and m["status"] == "passed"         # signed again, by code
    page = web.get("/settings/profile").text
    assert "Saved: your profile" in page and "need your approval again" in page
    assert "Saved: your profile" not in web.get("/settings/profile").text       # shown once
    assert saved(web.post("/settings/undo"))
    assert web.files() == before
    assert "nothing to undo" in web.post("/settings/undo").text


@pytest.mark.parametrize("form, why", [
    ({"name": ""}, "needs a name"), ({"github": "http://github.com/x"}, "https"),
    ({"linkedin": "https://a.example/x https://b.example/y"}, "https"),
    ({"email": "nope"}, "email"), ({"phone": "12"}, "phone"),
    ({"education_cgpa": "high"}, "number"), ({"skills": "Rust"}, "skill"),   # a field stands on it
    ({"do_not_contact": ""}, "cannot be changed here"), ({"mode": "auto"}, "cannot be changed here")])
def test_a_profile_save_that_breaks_a_rule_changes_nothing(web, form, why):
    before = web.files()
    refused(web, before, web.post("/settings/profile", base=web.base("profile"), **form), why)


def test_a_save_from_an_old_page_or_during_a_run_is_refused(web):
    before = web.files()
    refused(web, before, web.post("/settings/profile", base="old", name="B"), "reload")
    lock = web.root / "out" / "run.lock"
    db.acquire_lock(lock, datetime.now(LOCAL))
    r = web.post("/settings/profile", base=web.base("profile"), name="B")
    assert "a run is going" in r.text and web.files() == before and lock.exists()
    lock.unlink()
    refused(web, before, web.post("/settings/profile", base=web.base("profile"),
                                  name="Asha Rao"), "nothing changed")


def test_undo_is_refused_when_a_file_changed_later(web):
    saved(web.post("/settings/profile", base=web.base("profile"), goal="one"))
    p = web.root / "private" / "profile.yaml"
    p.write_text(p.read_text(encoding="utf-8") + "hobby: chess\n", encoding="utf-8")
    assert "changed after that save" in web.post("/settings/undo").text
    assert "hobby" in p.read_text(encoding="utf-8")


def test_a_renamed_project_is_renamed_everywhere_in_one_save(web):
    saved(web.post("/settings/item/projects", base=web.base(*THREE), item="Signal Lab",
                   name="Signal Studio"))
    st, pt = web.yaml("strategy"), web.yaml("pitches")
    assert st["fields"][1]["best_projects"] == ["Signal Studio"]
    assert st["fields"][1]["supported_by"]["projects"] == ["Signal Studio"]
    assert "Signal Studio" in pt["pitches"] and "Signal Lab" not in pt["pitches"]
    assert "Look at this too" in web.get("/settings/projects").text   # its pitch says the old name
    assert saved(web.post("/settings/undo")) and "Signal Lab" in web.yaml("pitches")["pitches"]


def test_status_is_a_list_and_a_used_project_cannot_go(web):
    b = web.base(*THREE)
    saved(web.post("/settings/item/projects", base=b, item="Agent Planner", name="Agent Planner",
                   status="finished", status_note="Nov 2026"))
    assert web.yaml("profile")["projects"][0]["status"] == "finished, Nov 2026"
    before, b = web.files(), web.base(*THREE)
    for form, why in (({"item": "Agent Planner", "name": "Agent Planner", "status": "live"}, "unknown"),
                      ({"item": "Agent Planner", "name": "signal lab"}, "two items"),
                      ({"item": "Gone", "name": "Gone"}, "not in the profile"),
                      ({"name": ""}, "write the name")):
        r = web.post("/settings/item/projects", base=b, **form)
        assert why in r.text and web.files() == before, why
    r = web.post("/settings/item/projects/remove", base=b, item="Signal Lab")
    assert "Signal Lab" in r.text and web.files() == before
    saved(web.post("/settings/item/projects", base=b, name="Bus Times", details="Predicts buses."))
    assert web.yaml("profile")["projects"][-1] == {"name": "Bus Times", "details": "Predicts buses.",
                                                   "status": "TODO"}
    saved(web.post("/settings/item/projects/remove", base=web.base(*THREE), item="Bus Times"))
    assert len(web.yaml("profile")["projects"]) == 2


# ---------------------------------------------------------------- pitches

def test_the_live_check_says_why_and_saves_nothing(web):
    before = web.files()
    r = web.post("/settings/pitch/check", item="VELQO", text="At VELQO I built a sales agent.")
    assert "the pitch must say" in r.text and 'class="err"' in r.text
    r = web.post("/settings/pitch/check", item="Signal Lab", text="I built Signal Lab.")
    assert 'class="okmsg"' in r.text and web.files() == before


def test_only_a_changed_pitch_can_block_a_save(web):
    before = web.files()
    refused(web, before, web.post("/settings/pitch", base=web.base("pitches"), item="VELQO",
                                  text="At VELQO I built it."), "must say")
    refused(web, before, web.post("/settings/about", base=web.base("pitches"),
                                  about_me="I want an internship.", q1="Ok?"), "paid")
    saved(web.post("/settings/pitch", base=web.base("pitches"), item="Signal Lab",
                   text="I built Signal Lab."))
    assert web.yaml("pitches")["pitches"]["Signal Lab"] == "I built Signal Lab."
    # a new status makes the old pitch wrong: a note, not a refusal
    saved(web.post("/settings/item/projects", base=web.base(*THREE), item="Signal Lab",
                   name="Signal Lab", status="design only"))
    assert "I designed" in web.get("/settings/projects").text


# ---------------------------------------------------------------- targets

def test_a_new_resume_link_is_opened_first_and_unsent_mails_follow(web):
    seed(web.conn, status="approved")
    b = web.base("strategy", "profile")
    before = web.files()
    refused(web, before, web.post("/settings/field", base=b, item="ai_agents", name="AI agents",
                                  resume_link="https://login.example/cv"), "asks for a login")
    new = "https://example.com/new.pdf"
    saved(web.post("/settings/field", base=b, item="ai_agents", name="AI agents", resume_link=new))
    m = web.conn.execute("SELECT body, status FROM mails").fetchone()
    assert new in m["body"] and m["status"] == "passed" and web.links[-1] == new


def test_fields_use_the_strategy_checks(web):
    before, b = web.files(), web.base("strategy", "profile")
    refused(web, before, web.post("/settings/field", base=b, item="ai_agents", name="AI agents",
                                  projects="Invented Project"), "not in profile.yaml")
    refused(web, before, web.post("/settings/field", base=b, name="Robots"), "write at least one line in: Kinds of company")
    refused(web, before, web.post("/settings/field", base=b, item="ai_agents", daily_limit="99"),
            "cannot be changed here")


def test_after_a_save_that_changes_scores_the_page_offers_a_refresh(web):
    seed(web.conn)
    saved(web.post("/settings/field", base=web.base("strategy", "profile"), item="ai_agents",
                   name="AI agents", search_words="AI startup\nchatbot company"))
    assert "Refresh now" in web.get("/settings/targets").text


def test_cities_and_remote(web):
    before = web.files()
    refused(web, before, web.post("/settings/cities", base=web.base("env"), REGION=" "), "city")
    saved(web.post("/settings/cities", base=web.base("env"), REGION="Pune\nNew Delhi"))
    s = load_settings(web.root / ".env", {})
    assert s.region == ["Pune", "New Delhi"] and s.remote is False


# ---------------------------------------------------------------- sending, AI, mode

@pytest.mark.parametrize("form, why", [
    ({"DAILY_NEW_LIMIT": "26"}, "25"), ({"DAILY_NEW_LIMIT": "0"}, "1"),
    ({"SEND_START": "08:59"}, "09:00-18:00"), ({"SEND_END": "18:01"}, "09:00-18:00"),
    ({"SEND_START": "11:00", "SEND_END": "10:00"}, "start before it ends"),
    ({"SEND_START": "soon"}, "09:30"), ({"MODE": "auto"}, "cannot be changed here"),
    ({"PAUSE": "false"}, "cannot be changed here"), ({"DB_PATH": "x"}, "cannot be changed here")])
def test_a_sending_save_that_breaks_a_rule_changes_nothing(web, form, why):
    refused(web, web.files(), web.post("/settings/sending", base=web.base("env"), **form), why)


def test_sending_settings_are_saved_and_only_their_lines_change(web):
    saved(web.post("/settings/sending", base=web.base("env"), DAILY_NEW_LIMIT="12",
                   SEND_START="10:00", SEND_END="17:30", SIGN_PHONE="true"))
    s = load_settings(web.root / ".env", {})
    assert (s.daily_new_limit, s.follow_ups, s.sign_phone, s.sign_github) == (12, False, True, False)
    text = (web.root / ".env").read_text(encoding="utf-8")
    assert text.startswith("# my settings\nMODE=dry-run\nREGION=Chennai\n") and KEY in text
    assert send.window_problem(s, NOW.replace(hour=17)) is None
    assert "10:00-17:30" in send.window_problem(s, NOW.replace(hour=9))


def test_the_window_and_the_weekday_rule_are_also_in_the_sender():
    wide = Settings.model_construct(send_start=datetime.min.time(), send_end=datetime.max.time())
    assert send.window_problem(wide, NOW.replace(hour=8, minute=59))
    assert send.window_problem(wide, NOW.replace(hour=18))
    assert "Saturday" in send.window_problem(Settings(), NOW.replace(day=26))
    for bad in ({"send_start": "8:59"}, {"send_end": "18:01"}, {"send_start": "12:00"}):
        with pytest.raises(ValueError):
            Settings(**bad)


def test_a_key_is_saved_but_never_shown_logged_or_put_in_an_error(web):
    new = "gsk_NEWNEWNEWNEWNEW9999"
    form = {"base": web.base("env"), "LLM_PROVIDER": "groq", "SCOUT_PROVIDER": "groq",
            "WRITER_PROVIDER": "groq", "CHECKER_PROVIDER": "groq", "ANTHROPIC_API_KEY": ""}
    saved(web.post("/settings/ai", **form, GROQ_API_KEY=new))
    assert load_settings(web.root / ".env", {}).groq_api_key.get_secret_value() == new
    page = web.get("/settings/ai").text
    assert new not in page and "GROQ_API_KEY: <span class=\"yes\">set" in page
    bad = "bad key with spaces\nMODE=auto"
    r = web.post("/settings/ai", **{**form, "base": web.base("env")}, GROQ_API_KEY=bad)
    assert "does not look like a key" in r.text and "bad key" not in r.text
    assert load_settings(web.root / ".env", {}).mode == "dry-run"
    log = (web.root / "out" / "log.jsonl").read_text(encoding="utf-8")
    assert new not in log and KEY not in log
    r = web.post("/settings/ai", **{**form, "base": web.base("env"), "WRITER_MODEL": "claude-x"})
    assert "is not from groq" in r.text


def test_env_values_cannot_add_a_line(web):
    for bad in ("Pune\nMODE=auto", "x' y", "${HOME}"):
        with pytest.raises(edit.Refused):
            edit.set_env("A=1\n", {"WRITER_MODEL": bad})
    assert edit.set_env("A=1\nexport A = 2", {"A": "3", "B": "a b"}) == "A=3\nB='a b'\n"


def test_mode_button_only_dry_run_and_review_with_the_word_typed_and_after_setup(web):
    def post(**f):
        return web.post("/settings/mode", base=web.base("env"), **f)
    before = web.files()
    refused(web, before, post(to="auto", typed="auto"), "only dry-run and review")
    refused(web, before, post(to="semi", typed="semi"), "only dry-run and review")
    refused(web, before, post(to="review", typed="yes"), "type review")
    token = web.root / "private" / "token.json"
    token.unlink()
    refused(web, before, post(to="review", typed="review"), "finish the setup first")
    token.write_text("{}", encoding="utf-8")
    saved(post(to="review", typed="Review"))
    assert load_settings(web.root / ".env", {}).mode == "review"
    assert "MODE: <b>review</b>" in web.get("/").text
    token.unlink()                                          # going back never needs a full setup
    saved(post(to="dry-run", typed="dry-run"))
    assert load_settings(web.root / ".env", {}).mode == "dry-run"


def test_another_site_cannot_save(web):
    before = web.files()
    for path in ("mode", "sending", "ai", "profile", "undo", "pitch"):
        r = web.client.post(f"/settings/{path}", data={"to": "review", "typed": "review"},
                            headers={"HX-Request": "true", "Sec-Fetch-Site": "cross-site"})
        assert r.status_code == 403
    assert web.files() == before


# ---------------------------------------------------------------- all or nothing; the setup check

def test_if_one_file_cannot_be_written_none_is(web, monkeypatch):
    before, real = web.files(), edit._write

    def write(path, data):
        if path.name == "pitches.yaml" and data != before["pitches"]:
            raise PermissionError("open in Notepad")
        real(path, data)
    monkeypatch.setattr(edit, "_write", write)
    r = web.post("/settings/item/projects", base=web.base(*THREE), item="Signal Lab", name="New Lab")
    assert "open in another program" in r.text and web.files() == before


def test_setup_check_reads_the_real_files_every_time(web):
    def gone():
        return setup_check.missing(load_settings(web.root / ".env", {}), web.root)
    assert gone() == {}
    (web.root / "private" / "token.json").unlink()
    p = web.root / "private" / "strategy.yaml"
    p.write_text(p.read_text(encoding="utf-8").replace(LINK, "TODO"), encoding="utf-8")
    env = web.root / ".env"
    env.write_text(re.sub("GROQ_API_KEY.*|REGION.*", "", env.read_text(encoding="utf-8")),
                   encoding="utf-8")
    assert list(gone()) == ["ai", "gmail", "resume_link", "cities"]
    (web.root / "private" / "profile.yaml").unlink()
    assert "profile" in gone()


def test_config_refuses_a_bad_window():
    with pytest.raises(ConfigError):
        load_settings(None, {"SEND_START": "07:00"})
    assert BODY and Settings().follow_ups and Settings().remote and not Settings().auto_send


def test_undo_never_switches_real_sending_back_on(web):
    def mode(to):
        return web.post("/settings/mode", base=web.base("env"), to=to, typed=to)
    saved(mode("review"))
    saved(mode("dry-run"))
    before = web.files()
    r = web.post("/settings/undo")
    assert "MODE button" in r.text and web.files() == before
    assert load_settings(web.root / ".env", {}).mode == "dry-run"
    saved(mode("review"))
    saved(web.post("/settings/undo"))                        # back to dry-run is always fine
    assert load_settings(web.root / ".env", {}).mode == "dry-run"


def test_words_that_yaml_reads_as_yes_or_no_stay_words(web):                          # B21
    saved(web.post("/settings/profile", base=web.base("profile"), name="Asha Rao",
                   skills="No\nYes\non\nOff\n12:30\nPython\nC++\nAI Agents"))
    assert web.yaml("profile")["skills"] == ["No", "Yes", "on", "Off", "12:30", "Python", "C++", "AI Agents"]
    assert "- Python\n" in (web.root / edit.FILES["profile"]).read_text(encoding="utf-8")


def test_a_save_says_so_when_only_the_mails_could_not_follow(web, monkeypatch):        # B19
    import sqlite3

    def busy(*a, **k):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr("outreach.approve.resign", busy)
    saved(web.post("/settings/profile", base=web.base("profile"), name="Asha R. Rao"))
    page = web.get("/settings/profile").text
    assert "Saved" in page and "were not updated" in page and "database is locked" in page
    assert web.yaml("profile")["name"] == "Asha R. Rao"


def test_an_ai_save_says_when_lm_studio_does_not_answer(web, monkeypatch):              # G11
    from outreach import llm

    def check(self):
        raise llm.AccountStop("LM Studio is not running")
    monkeypatch.setattr(llm.LMStudioProvider, "check", check)
    saved(web.post("/settings/ai", base=web.base("env"), LLM_PROVIDER="groq", SCOUT_PROVIDER="lmstudio",
                   LMSTUDIO_MODEL="some/model"))
    assert "LM Studio is not running" in web.get("/settings/ai").text


def test_the_time_zone_is_chosen_in_settings(web):                                     # G10
    form = dict(base=web.base("env"), DAILY_NEW_LIMIT="5", SEND_START="09:30", SEND_END="11:30")
    before = web.files()
    refused(web, before, web.post("/settings/sending", TIME_ZONE="Mars/Base", **form), "Asia/Kolkata")
    try:
        saved(web.post("/settings/sending", TIME_ZONE="Europe/Berlin", **form))
        page = web.get("/settings/sending").text
        assert 'value="Europe/Berlin"' in page and "clock of this computer" in page
        assert "Europe/Berlin" in web.get("/setup").text
    finally:
        load_settings(None, {})
