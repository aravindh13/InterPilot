"""Phase 11 A: Start my day, Find companies, Auto-send, start.bat. Fake Gmail reader, fake maps
program, fake Task Scheduler."""

import json
import re
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from outreach import autosend, day, db, finder, run, send
from outreach.config import Settings, load_settings
from outreach.dashboard import app as dash
from outreach.gmail_read import NoLogin, Offline, ReadError
from outreach.log import LOCAL
from outreach.strategy import parse_strategy
from outreach.tests.fakes import LINK, FakeGmail, seed
from outreach.tests.test_dashboard import HX
from outreach.tests.test_settings import Web, make_root
from outreach.tests.test_write import ML, PROFILE, field

NOW = datetime(2026, 12, 21, 9, 45, tzinfo=LOCAL)         # a Monday
STRAT = parse_strategy({"version": 1, "fields": [field(resume_link=LINK), ML]}, PROFILE)
MAPS = '{"title": "Pump AI", "web_site": "https://pump.example", "address": "Chennai"}\n'


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "out" / "t.db")
    db.init_db(c)
    return c


class Reader:
    def thread(self, tid): return []
    def bounces(self, day): return []


def go(conn, tmp_path, state=None, connect=lambda s: Reader(), pause=lambda: None, settings=None):
    """run_today with the day's steps, exactly as the dashboard job does it."""
    order, state = [], state or run.RunState()

    def pipeline(c, ctx, on_step=None):
        order.append("pipeline")
        for name in ("clean", "read", "scout", "contact", "write"):
            on_step(name)
            db.row_guard()
        return {"write": {"moved": 0}}
    ctx = SimpleNamespace(profile=PROFILE, strategy=STRAT)
    steps = day.make(settings or Settings(), tmp_path, state.notes, NOW, connect, pipeline)
    run.run_today(conn, ctx, state, tmp_path / "out", NOW, pause_check=pause, steps=steps)
    return state, order


# ---------------------------------------------------------------- Start my day

def test_the_day_reads_signs_imports_runs_and_ends_at_ready_to_review(conn, tmp_path):
    seed(conn, 2, status="approved")
    folder = tmp_path / day.SEARCHES
    folder.mkdir(parents=True)
    (folder / "maps-1.jsonl").write_text(MAPS, encoding="utf-8")
    (folder / "notes.txt").write_text("x", encoding="utf-8")
    state, order = go(conn, tmp_path)
    assert state.step == "done" and state.result == "2 mails ready to review" and order == ["pipeline"]
    text = " | ".join(state.notes)
    assert "2 need your approval again" in text and "maps-1.jsonl: 1 new companies" in text
    assert "notes.txt: not a search file" in text
    assert [p.name for p in folder.iterdir() if p.is_file()] == ["notes.txt"]
    assert len(list((folder / "done").iterdir())) == 1
    # never approves, never sends
    assert {r[0] for r in conn.execute("SELECT status FROM mails")} == {"passed"}
    state, _ = go(conn, tmp_path)                       # again: nothing twice
    assert not [n for n in state.notes if "maps-1" in n or "signature" in n]


@pytest.mark.parametrize("error, says", [(NoLogin("x"), "log in to the inbox once"),
                                         (Offline("check your internet"), "check your internet"),
                                         (ReadError(500, "down"), "could not be read (ReadError)"),
                                         (OSError("no network"), "could not be read (OSError)")])
def test_without_the_inbox_the_day_goes_on_but_makes_no_follow_up(conn, tmp_path, monkeypatch,
                                                                  error, says):
    def connect(s):
        raise error
    monkeypatch.setattr("outreach.followup.create_due", lambda *a: pytest.fail("follow-up made"))
    state, order = go(conn, tmp_path, connect=connect)
    assert says in state.notes[0] and order == ["pipeline"] and state.step == "done"


def test_follow_ups_only_when_they_are_on(conn, tmp_path, monkeypatch):
    made = []
    monkeypatch.setattr("outreach.followup.create_due", lambda *a: made.append(1) or [1, 2])
    state, _ = go(conn, tmp_path, settings=Settings(follow_ups=False))
    assert made == []
    state, _ = go(conn, tmp_path)
    assert made and "2 follow-ups made for your review" in state.notes


def test_stop_and_pause_work_before_every_step(conn, tmp_path):
    seen = set()
    for after in range(8):
        state = run.RunState()
        n = iter(range(100))

        def pause():
            return "test" if next(n) >= after else None
        go(conn, tmp_path, state, pause=pause)
        assert state.step == "paused" and "paused: test" in state.result
        seen.add(after)
    state = run.RunState()
    state.stop.set()
    _, order = go(conn, tmp_path, state)
    assert order == [] and "stopped from the dashboard" in state.result


def test_a_long_run_keeps_its_lock_fresh(conn, tmp_path):
    lock = tmp_path / "out" / "run.lock"
    db.acquire_lock(lock, NOW - timedelta(hours=9))
    go(conn, tmp_path)
    assert not db.acquire_lock(lock, datetime.now(LOCAL))         # still ours, not "old"


@pytest.mark.parametrize("name, head, want", [
    ("a.jsonl", "{}", "maps"), ("a.json", "[]", "apify"), ("a.csv", "name,site,subtypes", "outscraper"),
    ("a.csv", "name,website,notes", "manual"), ("a.xlsx", "", None)])
def test_the_kind_of_search_file(tmp_path, name, head, want):
    (tmp_path / name).write_text(head + "\n", encoding="utf-8")
    assert day.source_of(tmp_path / name) == want


# ---------------------------------------------------------------- Find companies

class FakeMaps:
    """Stands in for gmaps.exe."""
    pid = 4242

    def __init__(self, args, lines=(), found=2, code=0, hangs=False, **kw):
        self.args, self.kw, self.killed = args, kw, False
        Path(args[args.index("-results") + 1]).write_text(MAPS * found, encoding="utf-8")
        self.stdout, self.code, self.hangs = iter(lines), code, hangs
        self.returncode, self.polls = None, 0

    def poll(self):
        self.polls += 1
        if self.killed or (not self.hangs and self.polls > 2):
            self.returncode = self.code
        return self.returncode

    def kill(self):
        self.killed = True


@pytest.fixture
def maps(tmp_path, monkeypatch):
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools" / "gmaps.exe").write_bytes(b"")
    (tmp_path / "out").mkdir(exist_ok=True)
    monkeypatch.setattr(finder, "_kill", lambda p: p.poll() is None and p.kill())

    def go(now=NOW, stop=lambda: None, clock=None, **kw):
        made = []

        def popen(args, **pkw):
            made.append(FakeMaps(args, **kw, **pkw))
            return made[0]
        text = finder.find(tmp_path, tmp_path / "out", STRAT, ["Chennai", "Pune"], now, stop,
                           popen=popen, wait=0.01, **({"clock": clock} if clock else {}))
        return text, made[0]
    return go


def test_find_companies_is_slow_small_and_only_once_a_day(maps, tmp_path):
    text, p = maps()
    assert text.startswith("2 places found")
    assert p.args[p.args.index("-c") + 1] == "1" and int(p.args[p.args.index("-depth") + 1]) <= 3
    lines = Path(p.args[p.args.index("-input") + 1]).read_text(encoding="utf-8").splitlines()
    assert 0 < len(lines) <= finder.MAX_SEARCHES and lines[0].endswith(" in Chennai")
    assert len(list((tmp_path / day.SEARCHES).glob("maps-*.jsonl"))) == 1
    with pytest.raises(finder.Refused, match="already used today"):
        maps()
    assert maps(now=NOW + timedelta(days=1))[0].startswith("2 places")


def test_a_failed_run_also_uses_the_day(maps, tmp_path):
    def broken(*a, **kw):
        raise OSError("cannot start")
    with pytest.raises(OSError):
        finder.find(tmp_path, tmp_path / "out", STRAT, ["Pune"], NOW, popen=broken)
    with pytest.raises(finder.Refused, match="already used today"):
        maps()


@pytest.mark.parametrize("line", ["Please solve the CAPTCHA", "unusual traffic from your network",
                                  "status code: 429", "https://www.google.com/sorry/index"])
def test_a_block_stops_the_program_and_keeps_what_was_found(maps, line):
    text, p = maps(lines=["ok\n", line + "\n"], hangs=True)
    assert p.killed and "Google blocked" in text and text.startswith("2 places")


def test_a_normal_log_line_is_not_a_block():
    assert not finder.BLOCKED.search('{"jobid":"2429d908-429a","message":"starting scrapemate"}')


def test_stop_pause_and_the_time_limit_end_the_program(maps):
    calls = iter(range(100))
    text, p = maps(hangs=True, found=0, stop=lambda: "you pressed Stop" if next(calls) > 2 else None)
    assert p.killed and "you pressed Stop" in text


def test_the_time_limit(maps):
    t = iter(range(0, 10**9, 600))
    text, p = maps(hangs=True, clock=lambda: next(t))
    assert p.killed and "stopped after 20 minutes" in text


def test_the_searches_move_on_every_day():
    every, start = set(), 0
    s = SimpleNamespace(fields=[SimpleNamespace(search_words=[f"w{i}" for i in range(5)])])
    for _ in range(3):
        q, start = finder.queries(s, ["A", "B", "C", "D"], start)
        assert len(q) == 8
        every |= set(q)
    assert len(every) == 20


# ---------------------------------------------------------------- Auto-send

class FakeTasks:
    """A Task Scheduler with at most one task."""

    def __init__(self, args=None, fail=None):
        self.args, self.fail, self.calls, self.xml = args, fail, [], None

    def __call__(self, a):
        self.calls.append(a)
        if self.fail and self.fail in a:
            return 1, "ERROR: Access is denied."
        if a[0] == "powershell":
            return 0, "none" if self.args is None else json.dumps(
                {"args": self.args, "next": "2026-12-24 09:40", "last": "", "result": 267011})
        assert a[a.index("/TN") + 1] == autosend.TASK
        if "/Create" in a:
            self.xml = Path(a[a.index("/XML") + 1]).read_text(encoding="utf-16")
            self.args = autosend.ARGS
        elif "/Delete" in a:
            self.args = None
        return 0, "SUCCESS"


@pytest.fixture
def win(tmp_path):
    root = make_root(tmp_path)
    return autosend.Windows(root, FakeTasks(), root / "startup")


def auto(win):
    return load_settings(win.root / ".env", {}).auto_send


def test_the_task_runs_send_with_all_guards_on_weekdays(win):
    win.on(Settings(), NOW)
    ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
    x = ET.fromstring(re.sub(r"^<\?xml[^>]*\?>", "", win.run.xml))

    def get(tag):
        return x.find(f".//t:{tag}", ns).text
    assert get("Arguments") == "-m outreach.send --scheduled"
    assert get("StartBoundary") == "2026-12-22T09:40:00+05:30"
    assert [d.tag.split("}")[1] for d in x.find(".//t:DaysOfWeek", ns)] == [
        "Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]
    assert get("DisallowStartIfOnBatteries") == "false" and get("MultipleInstancesPolicy") == "IgnoreNew"
    assert auto(win) and win.status()["ours"]


def test_the_time_follows_the_sending_window():
    def at(a, b):
        return f"{autosend.start_at(Settings(send_start=a, send_end=b), NOW):%H:%M}"
    assert (at("9:30", "11:30"), at("9:00", "18:00")) == ("09:40", "09:40")
    assert (at("14:00", "17:00"), at("9:00", "9:40"), at("10:00", "10:05")) == ("14:10", "09:10", "10:04")


def test_off_removes_the_task_and_writes_false_first(win):
    win.on(Settings(), NOW)
    win.off()
    assert win.run.args is None and not auto(win)
    win.off()                                           # twice is fine
    win.on(Settings(), NOW)
    win.run.fail = "/Delete"
    with pytest.raises(autosend.TaskError, match="nothing will be sent"):
        win.off()
    assert not auto(win)


def test_if_windows_refuses_the_task_the_switch_stays_off(win):
    win.run.fail = "/Create"
    with pytest.raises(autosend.TaskError, match="did not create"):
        win.on(Settings(), NOW)
    assert not auto(win)


def test_start_with_windows_is_one_file(win):
    assert not win.starts_with_windows()
    win.set_startup(True)
    files = list(win.startup.iterdir())
    assert len(files) == 1 and "start.bat" in files[0].read_text(encoding="utf-8")
    win.set_startup(False)
    assert not win.starts_with_windows() and list(win.startup.iterdir()) == []


def real_send(conn, tmp_path, get_settings, gmail, scheduled=True):
    return send.run(conn, get_settings, gmail, rules=SimpleNamespace(never=(), 
        block_names=set(), contacted_names=set(), block_domains=set(), contacted_domains=set()),
        clock=lambda: NOW, out_dir=tmp_path / "out", version="v1", sleep=lambda s: None,
        rng=lambda a, b: 0, sent_log=tmp_path / "log.csv", real_db=tmp_path / "out" / "t.db",
        scheduled=scheduled, setup=dict)


def test_switching_off_stops_a_run_before_the_next_mail(conn, tmp_path):
    seed(conn, 3, status="approved")
    on = {"v": True}
    gmail = FakeGmail(on_send=lambda n: on.update(v=n < 2))      # switched off during mail 2
    rep = real_send(conn, tmp_path, lambda: Settings(mode="review", auto_send=on["v"]), gmail)
    assert len(gmail.sent) == 2 and rep.stopped == "Auto-send was switched off"
    assert conn.execute("SELECT COUNT(*) FROM mails WHERE status = 'approved'").fetchone()[0] == 1
    # a run you start by hand does not look at the switch
    assert len(real_send(conn, tmp_path, lambda: Settings(mode="review"), gmail, False).sent) == 1


def test_scheduled_and_switched_off_does_not_even_open_the_database(tmp_path, monkeypatch):
    s = Settings(mode="review", db_path=tmp_path / "out" / "t.db", log_path=tmp_path / "log")
    monkeypatch.setattr("outreach.config.load_settings", lambda: s)
    monkeypatch.setattr(sys, "stdout", sys.stdout)
    monkeypatch.setattr(sys, "stderr", sys.stderr)
    send.main(["--scheduled"])
    sys.stdout.close()
    last = json.loads((tmp_path / "out" / "last_send.json").read_text(encoding="utf-8"))
    assert last["stopped"] == "Auto-send is off" and last["scheduled"] and last["sent"] == 0
    assert not (tmp_path / "out" / "t.db").exists()
    assert "Auto-send is off" in (tmp_path / "out" / "send_task.log").read_text(encoding="utf-8")


# ---------------------------------------------------------------- the dashboard

@pytest.fixture
def web(tmp_path):
    w = Web(make_root(tmp_path))
    w.tasks = FakeTasks("-m outreach.send >> out\\send_task.log")       # an older task
    w.found = []

    def fake_find(root, out, strategy, cities, now, should_stop, progress):
        w.found.append(cities)
        progress(3)
        return "3 places found. Press Start my day to read them."
    w.app = dash.create_app(lambda: load_settings(w.root / ".env", {}), w.root,
                            ctx_builder=lambda s, c: SimpleNamespace(profile=PROFILE, strategy=STRAT),
                            clock=lambda: datetime.now(LOCAL), find_companies=fake_find,
                            windows=autosend.Windows(w.root, w.tasks, w.root / "startup"))
    w.client = type(w.client)(w.app, base_url="http://127.0.0.1:8765")
    return w


def test_the_auto_send_switch_on_the_page(web):
    page = web.get("/windows").text
    assert ">off<" in page and "older task" in page and "Switch on (weekdays 09:40)" in page
    page = web.post("/windows/autosend/on").text
    assert ">on<" in page and "2026-12-24 09:40" in page and "MODE is dry-run now" in page
    assert load_settings(web.root / ".env", {}).auto_send
    # a new window moves the task
    web.post("/settings/sending", base=web.base("env"), SEND_START="14:00", SEND_END="16:00")
    assert "T14:10:00+05:30" in web.tasks.xml
    page = web.post("/windows/autosend/off").text
    assert ">off<" in page and web.tasks.args is None
    assert web.post("/windows/mode/on").status_code == 404


def test_auto_send_needs_a_finished_setup(web):
    (web.root / "private" / "token.json").unlink()
    assert "finish the setup first" in web.post("/windows/autosend/on").text
    assert not any("/Create" in c for c in web.tasks.calls)
    assert not load_settings(web.root / ".env", {}).auto_send


def test_when_windows_does_not_answer_the_page_still_opens(web):
    web.tasks.fail = "powershell"
    assert "did not answer" in web.get("/windows").text and web.get("/").status_code == 200


def test_find_companies_button(web):
    assert "gmaps.exe is missing" in web.post("/find").text and web.found == []
    (web.root / "tools").mkdir()
    (web.root / "tools" / "gmaps.exe").write_bytes(b"")
    web.post("/find")
    web.app.state.thread.join(10)
    assert web.found == [["Chennai"]] and "3 places found" in web.get("/run/status").text
    assert not (web.root / "out" / "run.lock").exists()


def test_home_has_the_one_button(web):
    page = web.get("/").text
    assert "Start my day" in page and "Find companies" in page and 'hx-get="/windows"' in page


def test_the_default_job_is_the_day(web, monkeypatch):
    used = []

    def make(settings, root, notes, now):
        def steps(conn, ctx, on_step=None):
            used.append(root)
            notes.append("a <b>note</b>")
            return {"message": "2 mails ready to review"}
        return steps
    monkeypatch.setattr("outreach.day.make", make)
    web.client.post("/run", headers=HX)
    web.app.state.thread.join(10)
    page = web.get("/run/status").text
    assert used == [web.root] and "2 mails ready to review" in page and "&lt;b&gt;note" in page


def test_start_bat_runs_only_the_dashboard():
    text = (Path(send.__file__).parents[1] / "start.bat").read_text(encoding="utf-8")
    assert "-m outreach.dashboard --open" in text and "outreach.send" not in text


def test_the_day_and_the_finder_cannot_approve_or_send():
    root = Path(send.__file__).parent
    for name in ("day.py", "finder.py", "autosend.py", "settings_edit.py", "setup_check.py"):
        src = (root / name).read_text(encoding="utf-8")
        assert not re.search(r"import[^\n]*\b(send|gmail)\b|approve\.approve|auto_approve", src), name


def test_a_search_file_open_in_excel_does_not_stop_the_day(tmp_path, conn, monkeypatch):     # B17
    folder = tmp_path / "s"
    folder.mkdir()
    (folder / "a.jsonl").write_text(MAPS, encoding="utf-8")

    def locked(*a):
        raise PermissionError("used by another process")
    monkeypatch.setattr(day.os, "replace", locked)
    added, notes = day.import_searches(conn, folder, NOW)
    assert added == 1 and "open in another program" in notes[-1] and (folder / "a.jsonl").exists()
    assert day.import_searches(conn, folder, NOW)[0] == 0               # the next day: all known


def test_a_task_switched_off_in_windows_is_named():                                 # B26
    from fastapi.templating import Jinja2Templates
    page = Jinja2Templates(directory=str(Path(send.__file__).parent / "dashboard/templates"))
    html = page.get_template("_windows.html").render(
        s=Settings(auto_send=True, mode="review"), last=None, note=None, startup=False, missing={},
        at=NOW, task={"found": True, "ours": True, "disabled": True, "next": None, "last": None,
                      "result": "finished"})
    assert "switched off in Windows" in html and "are sent by themselves" not in html


def test_a_disabled_task_is_read_as_disabled(tmp_path):
    answer = {"args": autosend.ARGS, "state": "Disabled", "next": "", "last": "", "result": 0}
    assert autosend.Windows(tmp_path, lambda a: (0, json.dumps(answer))).status()["disabled"]


def test_start_with_windows_works_in_a_folder_with_other_letters(tmp_path):         # B30
    root = tmp_path / "\u0b85\u0bb0\u0bb5\u0bbf\u0ba8\u0bcd"
    w = autosend.Windows(root, FakeTasks(), tmp_path / "startup")
    w.set_startup(True)
    lines = next(w.startup.iterdir()).read_bytes().decode("utf-8").split("\r\n")
    assert lines.index("chcp 65001 >nul") < next(i for i, x in enumerate(lines) if root.name in x)


def test_start_bat_installs_again_when_the_packages_changed():                      # B31
    text = (Path(send.__file__).parents[1] / "start.bat").read_text(encoding="utf-8")
    assert 'fc /b pyproject.toml ".venv\\installed"' in text
    assert text.index("pip install") < text.index('copy /y pyproject.toml ".venv\\installed"')
