"""Phase 7B: the dashboard (R14). TestClient, a temporary folder and database, fake steps.

Nothing here opens the real tracker.db, reads .env or calls an AI or Gmail.
"""

import io
import json
import re
import threading
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from outreach import approve, db, run
from outreach.config import ConfigError, Settings
from outreach.dashboard import app as dash
from outreach.log import LOCAL
from outreach.tests.fakes import BODY, LINK, seed

HOME = "http://127.0.0.1:8765"
HX = {"HX-Request": "true", "Sec-Fetch-Site": "same-origin"}
PROFILE = """\
# Facts about Asha (a comment that must survive)
name: Asha
code_only:
  email: me@example.com
  phone: "9999911111"
skills: [Python]
projects:
  - {name: Agent Planner, details: Built an AI trip planner.}
"""
KEY = "sk-ant-SECRET-VALUE-0123456789"


class Env:
    def __init__(self, tmp_path, **settings):
        (tmp_path / "private").mkdir()
        (tmp_path / "private" / "profile.yaml").write_text(PROFILE, encoding="utf-8")
        self.root = tmp_path
        self.settings = Settings(db_path=tmp_path / "out" / "tracker.db",
                                 log_path=tmp_path / "out" / "log.jsonl", **settings)
        self.steps = lambda conn, ctx, on_step=None: {}
        self.ai = None
        self.app = dash.create_app(
            lambda: self.settings, tmp_path, ctx_builder=lambda s, c: SimpleNamespace(),
            run_steps=lambda *a, **kw: self.steps(*a, **kw),
            ai_factory=lambda s, c: self.ai, refresh_deps=lambda s, c: None)
        self.client = TestClient(self.app, base_url=HOME)
        self.conn = db.connect(self.settings.db_path)

    def get(self, url, **kw):
        return self.client.get(url, **kw)

    def post(self, url, **kw):
        return self.client.post(url, headers=HX, **kw)

    def seen(self, mid, **form):
        """The form as the page sends it: with the hash of the text it shows."""
        return {"seen": approve.load(self.conn, mid)["seen"], **form}

    def wait(self):
        t = getattr(self.app.state, "thread", None)
        if t:
            t.join(10)
            assert not t.is_alive()


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


@pytest.fixture
def files(monkeypatch):
    """A profile and strategy that can be read and that made the seeded mails (version v1)."""
    monkeypatch.setattr(dash, "load_strategy", lambda *a: SimpleNamespace(fields=[]))
    monkeypatch.setattr(dash, "profile_version", lambda *a: "v1")
    monkeypatch.setattr(dash.write, "code_links", lambda *a: {LINK})


def add_fact(conn, url, quote="We build agents for banks every day"):
    """A fact the Writer saw: its quote must be in one of the company's own sentences."""
    with conn:
        conn.execute("INSERT INTO sentences (company_id, url, text, score) VALUES (1, ?, ?, 1)",
                     (url, quote + "."))
        conn.execute("INSERT INTO facts (company_id, text, quote, url) VALUES (1, 'builds agents', "
                     "?, ?)", (quote, url))


def status_of(env, mid=1):
    return env.conn.execute("SELECT status, approved_hash FROM mails WHERE id = ?",
                            (mid,)).fetchone()


# ---------------------------------------------------------------- the 5 screens, PAUSE everywhere

@pytest.mark.parametrize("url", ["/", "/review", "/companies", "/profile", "/results"])
def test_every_screen_opens_and_has_pause_and_the_mode(env, url):
    r = env.get(url)
    assert r.status_code == 200
    assert 'hx-post="/pause"' in r.text and "MODE: <b>dry-run</b>" in r.text
    assert r.headers["content-security-policy"] == "default-src 'self'; frame-ancestors 'none'"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert "access-control-allow-origin" not in r.headers


def test_static_files_are_saved_locally_and_modules_load(env):
    js = env.get("/static/orb-status.js")
    assert js.status_code == 200 and "javascript" in js.headers["content-type"]
    assert env.get("/static/vendor/htmx/htmx.min.js").status_code == 200
    assert "http" not in re.sub(r"http://127|https?://[^\"' ]*w3\.org[^\"' ]*", "",
                                env.get("/").text.split("<main>")[0])    # no CDN in the head


# ---------------------------------------------------------------- Host and other websites

def test_wrong_host_gets_400(tmp_path):
    e = Env(tmp_path)
    for host in ("evil.example", "127.0.0.1:9999", "localhost.evil.example:8765"):
        c = TestClient(e.app, base_url=f"http://{host}")
        assert c.get("/").status_code == 400
    assert TestClient(e.app, base_url="http://localhost:8765").get("/").status_code == 200


@pytest.mark.parametrize("headers", [
    {},                                                       # no HX-Request
    {"HX-Request": "true"},                                   # no proof of the same site
    {"HX-Request": "true", "Sec-Fetch-Site": "cross-site"},
    {"HX-Request": "true", "Origin": "http://evil.example"},
    {"Sec-Fetch-Site": "same-origin"},                        # a plain form post, no HX-Request
])
def test_a_change_from_another_site_gets_403_and_changes_nothing(env, headers):
    (mid,) = seed(env.conn)
    r = env.client.post(f"/review/{mid}/approve", headers=headers)
    assert r.status_code == 403
    assert env.client.post("/pause", headers=headers).status_code == 403
    assert status_of(env)["status"] == "passed"
    assert db.pause_reason(env.conn, env.settings) is None


def test_own_origin_is_accepted_and_get_never_changes_anything(env):
    seed(env.conn)
    assert env.client.post("/pause", headers={"HX-Request": "true",
                                              "Origin": HOME}).status_code == 200
    db.clear_pause(env.conn)
    for url in ("/", "/review", "/companies", "/results", "/run/status", "/resume/status",
                "/review/1/edit", "/pause", "/run"):
        env.get(url)
    assert db.pause_reason(env.conn, env.settings) is None
    assert status_of(env)["status"] == "passed" and not env.app.state.run.running


# ---------------------------------------------------------------- approve, never send

def test_approve_sets_approved_and_sends_nothing(env, files):
    (mid,) = seed(env.conn)
    r = env.post(f"/review/{mid}/approve", data=env.seen(mid))
    assert "Approved. Nothing was sent." in r.text
    row = status_of(env)
    assert row["status"] == "approved" and row["approved_hash"]
    assert env.conn.execute("SELECT COUNT(*) FROM mails WHERE status IN "
                            "('sending','sent')").fetchone()[0] == 0
    assert not (env.root / "out" / "outbox").exists()
    assert "No mails are waiting" in r.text         # the next mail (none left) is shown


def test_an_old_mail_gets_a_button_that_redoes_only_its_company(env, monkeypatch):
    first, second = seed(env.conn, 2)
    monkeypatch.setattr(dash, "load_strategy", lambda *a: SimpleNamespace(fields=[]))
    monkeypatch.setattr(dash.write, "code_links", lambda *a: None)
    monkeypatch.setattr(dash, "profile_version", lambda *a: "new")
    seen = []
    monkeypatch.setattr(dash.resume, "refresh", lambda conn, deps, st, snap: (
        seen.append((deps.only, deps.keep_strategy)), setattr(st, "step", "done"),
        st.summary.update(companies=1, replaced=1)))
    app = dash.create_app(lambda: env.settings, env.root, ctx_builder=lambda s, c: None,
                          refresh_deps=lambda s, c: SimpleNamespace(only=None, keep_strategy=False))
    env.app, env.client = app, TestClient(app, base_url=HOME)
    with env.conn:
        env.conn.execute("UPDATE mails SET profile_version = 'old' WHERE id = ?", (first,))
        env.conn.execute("UPDATE mails SET profile_version = 'new' WHERE id = ?", (second,))
    pages = [env.get(f"/review?n={n}").text for n in (0, 1)]
    assert [f"/review/{first}/rewrite" in p for p in pages].count(True) == 1
    assert not any(f"/review/{second}/rewrite" in p for p in pages)
    assert "write it again first" in env.post(f"/review/{first}/approve", data=env.seen(first)).text
    assert "does not need" in env.post(f"/review/{second}/rewrite").text and seen == []
    assert env.post(f"/review/{first}/rewrite").status_code == 200
    env.wait()
    cid = env.conn.execute("SELECT k.company_id FROM mails m JOIN contacts k ON k.id = "
                           "m.contact_id WHERE m.id = ?", (first,)).fetchone()[0]
    assert seen == [(frozenset({cid}), True)]
    assert 'href="/review"' in env.get("/resume/status").text
    env.app.state.run.running = True            # a run is going: refused, nothing starts
    assert "already going" in env.post(f"/review/{first}/rewrite").text and len(seen) == 1
    env.app.state.run.running = False


def test_a_run_before_setup_says_finish_setup_first(env):
    def fails(s, c):
        raise dash.StrategyError("C:/some/path/strategy.yaml is missing")
    env.app = dash.create_app(lambda: env.settings, env.root, ctx_builder=fails)
    env.client = TestClient(env.app, base_url=HOME)
    env.post("/run")
    env.wait()
    page = env.get("/run/status").text
    assert "finish Setup first: " in page and "Target fields" in page and "some/path" not in page


def test_no_dashboard_file_imports_send_or_gmail_or_writes_sql():
    folder = Path(dash.__file__).parent
    files = [p for p in folder.rglob("*") if p.suffix in (".py", ".html", ".js")
             and "vendor" not in p.parts]
    assert len(files) > 10
    bad_import = re.compile(r"outreach\.send|from outreach import[^\n]*\bsend\b|outreach\.gmail"
                            r"|\bgmail\b\s*,|import[^\n]*\bgmail\b|google|smtplib")
    bad_sql = re.compile(r"\b(INSERT|UPDATE|DELETE)\b")
    for p in files:
        text = p.read_text(encoding="utf-8")
        if p.suffix == ".py":
            # the words in comments and strings of this file's own docstring are fine
            text = re.sub(r'""".*?"""', "", text, flags=re.S)
            assert not bad_import.search(re.sub(r"gmail_login|gmail_token_file", "", text)), p.name
        assert not bad_sql.search(text.replace("INSERT/UPDATE", "")), p.name
        assert not re.search(r"status\s*=\s*'(sending|sent)'", text), p.name


def test_red_warning_needs_a_clear_yes(env, files):
    (mid,) = seed(env.conn, warnings=["RED: the number 40 is not in a fact"])
    page = env.get("/review").text
    assert 'name="red_ok"' in page and "required" in page
    assert "explicit yes" in env.post(f"/review/{mid}/approve", data=env.seen(mid)).text
    assert status_of(env)["status"] == "passed"                  # no yes: refused
    r = env.post(f"/review/{mid}/approve", data=env.seen(mid, red_ok="yes"))
    assert status_of(env)["status"] == "approved" and "Approved" in r.text


def test_reject_needs_a_reason(env):
    (mid,) = seed(env.conn)
    assert "reason is needed" in env.post(f"/review/{mid}/reject", data={"reason": " "}).text
    assert status_of(env)["status"] == "passed"
    env.post(f"/review/{mid}/reject", data={"reason": "wrong company"})
    assert status_of(env)["status"] == "rejected"


def test_review_page_has_the_keys_and_the_facts_next_to_the_mail(env):
    (mid,) = seed(env.conn)
    add_fact(env.conn, "https://co1.example/about")
    page = env.get("/review").text
    for key in ("btn-approve", "btn-edit", "btn-reject", "reject-reason"):
        assert f'id="{key}"' in page
    assert "We build agents for banks every day" in page
    assert 'href="https://co1.example/about" rel="noopener noreferrer"' in page
    assert "a@co1.example" in page and "https://co1.example/team" in page
    keys = env.get("/static/keys.js").text
    assert all(f'"{k}"' in keys or f"{k}:" in keys for k in "are")


def test_a_javascript_link_is_text_not_a_link(env):
    (mid,) = seed(env.conn)
    add_fact(env.conn, "javascript:alert(1)")
    page = env.get("/review").text
    assert "javascript:alert(1)" in page and 'href="javascript' not in page


# ---------------------------------------------------------------- edit

def test_editing_an_approved_mail_removes_the_approval_and_checks_again(env, files):
    (mid,) = seed(env.conn, status="approved")
    assert status_of(env)["status"] == "approved"
    assert "Subject:" in env.get(f"/review/{mid}/edit").text
    new = "Subject: Paid intern\n\n" + BODY.replace("Hi team", "Hello team")
    r = env.post(f"/review/{mid}/edit", data=env.seen(mid, text=new))
    row = env.conn.execute("SELECT status, approved_hash, body, warnings, fixed_by_hand FROM "
                           "mails WHERE id = ?", (mid,)).fetchone()
    assert row["status"] == "passed" and row["approved_hash"] is None
    assert "Hello team" in row["body"] and row["fixed_by_hand"] == 1
    assert "approval removed" in r.text
    # the checks run again: removing the opt-out line gives a RED warning
    bad = "Subject: Paid intern\n\n" + BODY.replace("If this isn't for you, reply no and I won't "
                                                    "write again.", "Bye")
    env.post(f"/review/{mid}/edit", data=env.seen(mid, text=bad))
    assert "RED" in env.conn.execute("SELECT warnings FROM mails WHERE id = 1").fetchone()[0]


def test_a_bad_edit_is_refused_with_the_reason(env):
    (mid,) = seed(env.conn)
    r = env.post(f"/review/{mid}/edit", data={"text": "no subject line\n\nbody"})
    assert "must start with" in r.text and "<textarea" in r.text
    assert "no subject line\n\nbody</textarea>" in r.text      # B1: the typed text is still there


def test_only_the_text_that_was_shown_can_be_approved_or_edited(env, files):       # B3
    (mid,) = seed(env.conn)
    old = env.seen(mid)
    assert f'name="seen" value="{old["seen"]}"' in env.get("/review").text
    with env.conn:                              # another tab, a new signature, a new link
        env.conn.execute("UPDATE mails SET body = body || ' Best' WHERE id = ?", (mid,))
    for form in (old, {}):                      # also a page that sends no hash
        r = env.post(f"/review/{mid}/approve", data=form)
        assert "changed after you opened it" in r.text and status_of(env)["status"] == "passed"
    r = env.post(f"/review/{mid}/edit", data={**old, "text": "Subject: Mine\n\nMy own text"})
    assert "changed after you opened it" in r.text
    assert "My own text</textarea>" in r.text and "Asha Best</pre>" in r.text    # both are shown
    assert approve.load(env.conn, mid)["body"].endswith("Asha Best")
    env.post(f"/review/{mid}/approve", data=env.seen(mid))
    assert status_of(env)["status"] == "approved"


@pytest.mark.parametrize("name, text", [("strategy.yaml", None), ("strategy.yaml", "fields: ["),
                                        ("strategy.yaml", "fields: []"), ("profile.yaml", "a: [")])
def test_files_that_cannot_be_read_refuse_approve_and_edit(env, name, text):       # B6
    (mid,) = seed(env.conn, version="very old")
    if text is not None:
        (env.root / "private" / name).write_text(text, encoding="utf-8")
    r = env.post(f"/review/{mid}/approve", data=env.seen(mid))
    assert "cannot be read" in r.text and status_of(env)["status"] == "passed"
    r = env.post(f"/review/{mid}/edit", data=env.seen(mid, text="Subject: a\n\nmy words"))
    assert "cannot be read" in r.text and "my words</textarea>" in r.text


def test_a_refused_reject_keeps_the_reason(env):                            # B1
    (mid,) = seed(env.conn)
    env.app.state.run.running, env.app.state.refresh.step = True, "scores"
    r = env.post(f"/review/{mid}/reject", data={"reason": 'says "agency"'})
    env.app.state.run.running = False
    assert "refresh is running" in r.text and 'value="says &#34;agency&#34;"' in r.text


# ---------------------------------------------------------------- Run today

def test_a_second_run_today_is_refused_and_the_lock_is_freed(env):
    gate, started = threading.Event(), threading.Event()

    def steps(conn, ctx, on_step=None):
        on_step("scout")
        started.set()
        gate.wait(10)
        return {}
    env.steps = steps
    assert "refused" not in env.post("/run").text
    assert started.wait(10)
    assert (env.root / "out" / "run.lock").exists()
    assert "already going" in env.post("/run").text
    assert 'data-step="scout"' in env.get("/run/status").text
    gate.set()
    env.wait()
    assert not (env.root / "out" / "run.lock").exists()
    assert not env.app.state.run.running
    assert "already going" not in env.post("/run").text      # a new run may start now
    env.wait()


def test_a_terminal_run_holds_the_same_lock(env):
    from datetime import datetime
    db.acquire_lock(env.root / "out" / "run.lock", datetime.now())
    r = env.post("/run")
    assert "run.lock" in r.text and not env.app.state.run.running


def test_the_run_panel_shows_the_real_step_and_count(env):
    st = env.app.state.run
    st.running, st.step, st.done, st.total = True, "scout", 3, 12
    html = env.get("/run/status").text
    assert 'data-step="scout"' in html and "Scoring: 3 of 12" in html
    st.running, st.step, st.last_error = False, "error", "RuntimeError: boom"
    assert "Last error: RuntimeError: boom" in env.get("/run/status").text
    st.step, st.last_error = "done", None


def add_companies(conn, n):
    for i in range(n):
        db.add_company(conn, f"Co{i}", f"co{i}.example", "test")


def stepper(env, seen):
    """A fake step that does what every real one does: db.run_step over the rows."""
    def steps(conn, ctx, on_step=None):
        on_step("clean")

        def work(row):
            seen.append(row["id"])
            if len(seen) == 1:
                env.after_first()
        return {"clean": db.run_step(conn, "new", "cleaned", work)}
    return steps


def test_stop_then_continue_has_no_duplicates(env):
    add_companies(env.conn, 4)
    seen = []
    env.steps = stepper(env, seen)
    env.after_first = env.app.state.run.stop.set          # "Stop" pressed during company 1
    env.post("/run")
    env.wait()
    assert seen == [1]                                    # it finished the one it was on
    assert env.conn.execute("SELECT COUNT(*) FROM companies WHERE stage = 'cleaned'"
                            ).fetchone()[0] == 1
    assert "Press Start my day to continue" in env.app.state.run.result
    env.after_first = lambda: None
    env.post("/run")
    env.wait()
    assert sorted(seen) == [1, 2, 3, 4] and len(seen) == len(set(seen))
    assert (env.root / "out" / "review.md").exists()


def test_the_stop_button_sets_the_flag(env):
    env.app.state.run.running, env.app.state.run.step = True, "scout"
    assert "(stopping)" in env.post("/run/stop").text
    env.app.state.run.running, env.app.state.run.step = False, "done"
    env.app.state.run.stop.clear()


def test_pause_stops_the_job_before_the_next_company(env):
    add_companies(env.conn, 3)
    seen = []
    env.steps = stepper(env, seen)
    env.after_first = lambda: env.post("/pause")          # PAUSE pressed while company 1 works
    env.post("/run")
    env.wait()
    assert seen == [1]                                    # company 1 finished, 2 never started
    assert env.app.state.run.step == "paused"
    assert env.conn.execute("SELECT stage FROM companies WHERE id = 2").fetchone()[0] == "new"
    assert db.pause_reason(env.conn, env.settings) == "paused from dashboard"


def test_pause_from_env_is_shown_and_cannot_be_cleared_here(tmp_path):
    e = Env(tmp_path, pause=True)
    page = e.get("/").text
    assert "PAUSED: PAUSE=true in .env" in page and "hx-post=\"/unpause\"" not in page
    e.post("/unpause")
    assert "PAUSED" in e.get("/").text


def test_unpause_asks_first_and_clears_only_the_flag(env):
    env.post("/pause")
    page = env.get("/").text
    assert "hx-confirm" in page and "paused from dashboard" in page
    env.post("/unpause")
    assert db.pause_reason(env.conn, env.settings) is None


def test_a_crash_in_a_step_is_shown_and_frees_the_lock(env):
    def boom(conn, ctx, on_step=None):
        raise RuntimeError("no internet")
    env.steps = boom
    env.post("/run")
    env.wait()
    assert env.app.state.run.last_error == "RuntimeError: no internet"
    assert not (env.root / "out" / "run.lock").exists()


# ---------------------------------------------------------------- keys and mode

def test_keys_show_set_or_missing_and_never_the_value(tmp_path):
    e = Env(tmp_path, anthropic_api_key=KEY, mode="review")
    for url in ("/", "/review", "/companies", "/profile", "/results", "/resume"):
        assert KEY not in e.get(url).text and "SECRET-VALUE" not in e.get(url).text
    home = e.get("/").text
    assert re.search(r"anthropic_api_key</td><td class=\"yes\">set<", home)
    assert re.search(r"groq_api_key</td><td class=\"no\">missing<", home)
    assert "MODE: <b>review</b>" in home


def test_only_the_settings_mode_form_can_change_the_mode(env):
    """Its rules (dry-run and review only, after setup, typed word) are in test_settings.py."""
    paths = {getattr(r, "path", "") for r in env.app.routes}
    assert [p for p in paths if "mode" in p or "env" in p] == ["/settings/mode"]
    assert env.post("/mode", data={"mode": "auto"}).status_code in (404, 405)
    assert env.post("/settings", data={"mode": "auto"}).status_code in (404, 405)
    assert env.settings.mode == "dry-run"
    for p in Path(dash.__file__).parent.glob("*.py"):       # .env is only read by settings_edit
        src = p.read_text(encoding="utf-8")
        assert "dotenv" not in src and '".env"' not in src, p.name


# ---------------------------------------------------------------- website text is text

XSS = "<script>alert(1)</script>"


def test_website_text_is_always_shown_as_text(env):
    (mid,) = seed(env.conn)
    with env.conn:
        env.conn.execute("UPDATE companies SET name = ?, reason = ?, website = ? WHERE id = 1",
                         (f"Co {XSS}", XSS, "javascript:" + XSS))
        env.conn.execute("INSERT INTO sentences (company_id, url, text, score) VALUES "
                         "(1, 'https://x.example/a', ?, 1)", (XSS,))
        env.conn.execute("INSERT INTO facts (company_id, text, quote, url) VALUES (1, 't', ?, "
                         "'https://x.example/b')", (f"We build {XSS} things for banks",))
        env.conn.execute("UPDATE mails SET body = body || ?, warnings = ? WHERE id = 1",
                         (XSS, f'["yellow: {XSS}"]'))
    for url in ("/review", "/companies", "/"):
        page = env.get(url).text
        assert XSS not in page, url
        assert "&lt;script&gt;" in page or url == "/", url
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in env.get("/companies").text
    assert "<script>alert" not in env.get("/review").text
    assert 'href="javascript' not in env.get("/companies").text


def test_templates_never_use_safe_or_inline_scripts():
    for p in (Path(dash.__file__).parent / "templates").glob("*.html"):
        text = p.read_text(encoding="utf-8")
        assert "|safe" not in text and "| safe" not in text and "autoescape" not in text, p.name
        assert "hx-on" not in text and not re.search(r"<script(?![^>]*\bsrc=)", text), p.name
        assert not re.search(r"\sstyle=|\sonclick=", text), p.name


# ---------------------------------------------------------------- companies, home, results

def test_release_a_held_company_with_a_note(env):
    cid = db.add_company(env.conn, "Held Co", "held.example", "test")
    db.move(env.conn, cid, "cleaned")
    db.hold(env.conn, cid, "needs a look")
    page = env.get("/companies").text
    assert "needs a look" in page and "Release" in page
    assert "needs a note" in env.post(f"/companies/{cid}/release",
                                      data={"to_stage": "cleaned", "note": " "}).text
    assert "released" in env.post(f"/companies/{cid}/release",
                                  data={"to_stage": "cleaned", "note": "checked by hand"}).text
    assert env.conn.execute("SELECT stage FROM companies WHERE id = ?", (cid,)
                            ).fetchone()[0] == "cleaned"


def test_websites_that_could_not_be_read_go_back_with_one_button(env):
    reasons = ["no readable page (home: under 100 words)", "site not answering (timeout)",
               "robots.txt unavailable (HTTP 500)", "review list", "replied, said no or bounced: x"]
    ids = [db.add_company(env.conn, f"H{i}", f"h{i}.example", "test") for i in range(5)]
    for cid, why in zip(ids, reasons):
        db.move(env.conn, cid, "cleaned")
        db.hold(env.conn, cid, why)
    assert "3 websites could not be read" in " ".join(env.get("/companies").text.split())
    assert "3 websites will be read again" in env.post("/companies/read-again").text
    stages = [r["stage"] for r in env.conn.execute("SELECT stage FROM companies ORDER BY id")]
    assert stages[-5:] == ["cleaned"] * 3 + ["held"] * 2
    page = env.get("/companies").text
    assert "could not be read" not in page


def test_waiting_companies_say_what_they_wait_for(env):
    cid = db.add_company(env.conn, "Read Co", "readco.example", "test")
    db.move(env.conn, cid, "cleaned")
    assert "Website not read yet" in env.get("/companies").text
    db.move(env.conn, cid, "read")
    assert "Website read. Waiting for the AI score" in env.get("/companies").text


def test_companies_search_and_stage_filter(env):
    add_companies(env.conn, 3)
    assert "Co1" in env.get("/companies?q=co1").text and "Co2" not in env.get("/companies?q=co1").text
    assert "No companies match" in env.get("/companies?stage=held").text


def test_home_shows_sent_today_the_limit_and_reply_alerts(env):
    seed(env.conn)
    with env.conn:
        env.conn.execute("INSERT INTO events (mail_id, company_id, type, note) VALUES "
                         "(1, 1, 'reply', 'wants a call')")
    page = env.get("/").text
    assert "0 of 5" in page and "Replies to answer" in page
    assert "Co1</b> wrote back" in page
    assert "I answered" in page
    env.post("/companies/1/answered")
    assert "No reply is waiting" in env.get("/").text
    assert "Mails ready for review: <b>1</b>" in page


def test_mark_a_reply_cancels_unsent_mails(env):
    seed(env.conn, status="approved")
    assert "1 unsent mails cancelled" in env.post("/companies/1/mark", data={"kind": "reply"}).text
    assert status_of(env)["status"] == "cancelled"
    assert "no company" in env.post("/companies/99/mark", data={"kind": "reply"}).text


def test_profile_screen_marks_todo_and_targets(env):
    (env.root / "private" / "profile.yaml").write_text(
        PROFILE.replace("{name: Agent Planner, details: Built an AI trip planner.}",
                        "{name: Agent Planner, details: TODO, target_not_achieved: targeting 30%}"),
        encoding="utf-8")
    page = env.get("/profile").text
    assert '<span class="todo">TODO</span>' in page
    assert "not achieved, never used in mails" in page and "targeting 30%" in page
    assert not env.post("/profile").status_code == 200


def test_results_shows_the_status_numbers(env):
    seed(env.conn, status="approved")
    page = env.get("/results").text
    assert "Bounce rate" in page and "Reply rate" in page and "Fixed by hand" in page
    assert "AI tokens" in page


def test_home_renders_while_a_run_is_going_and_while_a_refresh_is_going(env):
    st = env.app.state
    st.run.running, st.run.step, st.run.done, st.run.total = True, "contact", 2, 9
    assert "Finding contacts: 2 of 9" in env.get("/").text
    st.refresh.step = "scores"
    assert "Refreshing after the new resume: scores" in env.get("/").text
    st.run.running, st.run.step, st.refresh.step = False, "done", "idle"


def test_keys_still_work_after_clicking_a_tick_box_or_button():
    js = (Path(dash.__file__).parent / "static" / "keys.js").read_text(encoding="utf-8")
    # only typing fields stop the keys; the RED "yes" tick box keeps the A key working
    assert "input:not([type=checkbox])" in js and "textarea" in js and "select" in js
    assert "/^(INPUT" not in js


# ---------------------------------------------------------------- UI polish (sidebar, top bar, panel)

def test_sidebar_has_a_count_badge_and_the_top_bar_has_the_numbers(env):
    seed(env.conn, n=2)
    page = env.get("/").text
    assert 'aria-label="2 to look at"' in page            # Review mails: 2 passed mails
    assert page.count('class="badge') == 6      # 5 and Setup, until it is complete
    assert "Sent today" in page and "Groq tokens left today" in page
    assert re.search(r"Groq tokens left today</span>\s*<span class=\"v\">n/a<", page)


def test_groq_tokens_left_counts_the_last_24_hours(tmp_path):
    import time
    e = Env(tmp_path, writer_provider="groq", groq_tpd=1000,
            usage_db_path=tmp_path / "out" / "usage.db")
    from outreach import llm
    u = llm.usage_db(e.settings.usage_db_path)
    with u:
        u.execute("INSERT INTO llm_usage (provider, at, tokens) VALUES ('groq', ?, 300)", (time.time(),))
        u.execute("INSERT INTO llm_usage (provider, at, tokens) VALUES ('groq', ?, 900)",
                  (time.time() - 200_000,))               # older than a day: not counted
    assert re.search(r"Groq tokens left today</span>\s*<span class=\"v\">700<", e.get("/").text)


def test_review_moves_on_to_the_next_mail_and_skip_is_a_link(env, files):
    seed(env.conn, n=3)
    page = env.get("/review?n=1").text
    assert "2 of 3" in page and 'href="/review?n=2"' in page and 'id="btn-skip"' in page
    r = env.post("/review/2/approve?n=1", data=env.seen(2))
    assert "Approved" in r.text and "2 of 2" in r.text         # mail 3 is now at position 2
    assert "Co3" in r.text


def test_review_shows_the_field_and_the_warnings_red_first(env):
    seed(env.conn, warnings=["yellow: long line", "RED: the number 40 is not in a fact"])
    with env.conn:
        env.conn.execute("UPDATE companies SET scout_json = ? WHERE id = 1",
                         ('{"best_field": "ai_agents", "best_project": "Trip Planner"}',))
    page = env.get("/review").text
    assert "ai_agents" in page and "Trip Planner" in page
    assert page.index("RED: the number 40") < page.index("yellow: long line")


def test_company_panel_shows_the_details_as_text(env):
    seed(env.conn)
    add_fact(env.conn, "https://co1.example/about")
    with env.conn:
        env.conn.execute("INSERT INTO sentences (company_id, url, text, score) VALUES "
                         "(1, 'https://co1.example/a', ?, 1)", (XSS,))
    r = env.get("/companies/1/panel")
    assert "We build agents for banks every day" in r.text and "a@co1.example" in r.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in r.text and XSS not in r.text
    assert "not found" in env.get("/companies/99/panel").text


def test_results_lists_replies_with_reply_today(env):
    seed(env.conn)
    assert "No replies yet" in env.get("/results").text
    with env.conn:
        env.conn.execute("INSERT INTO events (mail_id, company_id, type, note) VALUES "
                         "(1, 1, 'reply', 'wants a call')")
    page = env.get("/results").text
    assert "Reply today" in page and "wants a call" in page
    env.post("/companies/1/answered")
    assert "Answered" in env.get("/results").text


def test_how_a_run_ended_is_in_the_log(env):
    def steps(conn, ctx, on_step=None):
        raise db.Stop("token limit: used up")
    env.steps = steps
    env.post("/run")
    env.wait()
    last = json.loads(Path(env.settings.log_path).read_text(encoding="utf-8").splitlines()[-1])
    assert last["action"] == "day" and "token limit" in last["result"]


# ---------------------------------------------------------------- while a refresh runs, and after

def test_while_a_refresh_runs_nothing_can_be_changed_that_a_failure_would_undo(env):
    (mid,) = seed(env.conn)
    before = [tuple(r) for r in env.conn.execute("SELECT * FROM mails")]
    env.app.state.run.running, env.app.state.refresh.step = True, "scores"
    for url in (f"/review/{mid}/approve", f"/review/{mid}/reject", f"/review/{mid}/edit",
                "/companies/1/release", "/companies/1/mark", "/companies/1/answered",
                "/companies/read-again", f"/mails/{mid}/stuck", "/resume/save", "/resume/undo"):
        r = env.post(url, data={"reason": "x", "kind": "no", "text": "Subject: a\n\nb"})
        assert "refresh is running" in r.text, url
    assert [tuple(r) for r in env.conn.execute("SELECT * FROM mails")] == before
    assert env.conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0
    env.post("/pause")                                       # PAUSE works at any time
    env.post("/unpause")                                     # but it is not taken away now
    assert db.pause_reason(env.conn, env.settings) == "paused from dashboard"
    env.app.state.run.running, env.app.state.refresh.step = False, "done"
    assert "refresh is running" not in env.post(f"/review/{mid}/reject", data={"reason": "x"}).text
    assert status_of(env, mid)["status"] == "rejected"


def test_a_refresh_that_cannot_start_says_why(env):
    def no_key(s, c):
        raise db.Stop("GROQ_API_KEY is missing")
    env.app = dash.create_app(lambda: env.settings, env.root, refresh_deps=no_key)
    env.client = TestClient(env.app, base_url=HOME)
    env.post("/resume/refresh", data={"yes": "yes"})
    env.wait()
    text = env.get("/resume/status").text
    assert "Refresh failed" in text and "GROQ_API_KEY is missing" in text
    assert not (env.root / "out" / "run.lock").exists() and not env.app.state.run.running


def test_the_companies_page_shows_more_than_200(env):
    with env.conn:
        env.conn.executemany("INSERT INTO companies (name, domain, source) VALUES (?, ?, 'test')",
                             [(f"Firm{i:03}", f"firm{i}.example") for i in range(205)])
    assert "Firm000" in env.get("/companies").text


# ---------------------------------------------------------------- B8: a job always ends and says why

def job_app(env, **kw):
    env.app = dash.create_app(kw.pop("get", lambda: env.settings), env.root, **kw)
    env.client = TestClient(env.app, base_url=HOME)


def test_a_refresh_that_cannot_copy_the_files_ends_and_says_why(env):
    paths = env.app.state.paths
    paths.profile.unlink()
    job_app(env, refresh_deps=lambda s, c: SimpleNamespace(
        keep_strategy=False, profile_path=paths.profile, strategy_path=paths.strategy))
    env.post("/resume/refresh", data={"yes": "yes"})
    env.wait()
    assert env.app.state.refresh.step == "failed" and not env.app.state.run.running
    assert not paths.lock.exists() and "FileNotFoundError" in env.get("/run/status").text


@pytest.mark.parametrize("url", ["/run", "/resume/refresh"])
def test_a_bad_env_in_the_middle_ends_the_job_and_frees_the_lock(env, url):
    def get():
        if threading.current_thread() is getattr(env.app.state, "thread", None):
            raise ConfigError("Bad setting in .env: DAILY_NEW_LIMIT")
        return env.settings
    job_app(env, get=get)
    env.post(url, data={"yes": "yes"})
    env.wait()
    st = env.app.state
    assert "DAILY_NEW_LIMIT" in (st.run.last_error if url == "/run" else st.refresh.error)
    assert not st.run.running and not st.paths.lock.exists()


def test_a_log_that_cannot_be_written_does_not_block_the_buttons(env, monkeypatch):
    def full(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(dash, "log", full)
    monkeypatch.setattr(threading, "excepthook", lambda a: None)
    env.post("/run")
    env.wait()
    assert not env.app.state.run.running and not env.app.state.paths.lock.exists()


def test_the_lock_is_freed_although_another_program_reads_it(tmp_path):
    p = tmp_path / "run.lock"
    assert db.acquire_lock(p, datetime.now(LOCAL))
    f = p.open()
    threading.Timer(0.3, f.close).start()
    db.unlock(p)
    assert not p.exists()


# ---------------------------------------------------------------- B14: a file that cannot be read

def test_a_bad_line_in_env_is_named_on_every_page_and_pause_still_works(env):
    bad = []

    def get():
        if bad:
            raise ConfigError("Bad setting in .env:\n  DAILY_NEW_LIMIT: at most 25")
        return env.settings
    job_app(env, get=get)
    bad.append(1)
    for url in ("/", "/review", "/companies", "/results", "/settings/sending", "/setup"):
        r = env.get(url)
        assert "DAILY_NEW_LIMIT" in r.text and 'hx-post="/pause"' in r.text, url
        assert "Traceback" not in r.text
    assert "DAILY_NEW_LIMIT" in env.post("/run").text                      # a small panel, not a page
    assert "PAUSED" in env.post("/pause").text
    assert db.pause_reason(env.conn, env.settings) == "paused from dashboard"
    env.app.state.thread.join(10)


def test_a_profile_in_an_old_windows_encoding_is_named(env):
    env.app.state.paths.profile.write_bytes("name: Zoë\nskills: [Python]\n".encode("cp1252"))
    for url in ("/", "/review", "/profile", "/settings/profile", "/settings/projects", "/setup"):
        r = env.get(url)
        assert "Traceback" not in r.text and (r.status_code == 200 or "UTF-8" in r.text), url
    assert "UTF-8" in env.get("/settings/profile").text


def test_a_scheduled_send_with_a_bad_env_leaves_a_note(tmp_path, monkeypatch, capsys):
    from outreach import config, send

    def bad(*a):
        raise ConfigError("Bad setting in .env: DAILY_NEW_LIMIT")
    monkeypatch.setattr(config, "load_settings", bad)
    monkeypatch.setattr(config, "ROOT", tmp_path)
    monkeypatch.setattr("sys.stdout", io.StringIO())
    monkeypatch.setattr("sys.stderr", io.StringIO())
    send.main(["--scheduled"])
    last = json.loads((tmp_path / "out" / "last_send.json").read_text(encoding="utf-8"))
    assert "DAILY_NEW_LIMIT" in last["stopped"] and last["scheduled"] and last["sent"] == 0
