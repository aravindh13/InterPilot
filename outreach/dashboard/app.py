"""The local dashboard (SYSTEM_DESIGN.md 3.9, PRD R14). Screens, no rules of its own.

Every button calls the function the matching command calls: approve.*, db.release, mark.*,
status.report, run.run_today, resume.*. This package never sends and never imports send.py or
the Gmail client, and it writes nothing to the database itself (a test reads the source).
It serves 127.0.0.1 only. The page code is async so a request and its sqlite connection stay
on one thread. Work that asks an AI runs in its own thread, so PAUSE and Stop always answer.
"""

import json
import mimetypes
import sqlite3
import subprocess
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import yaml
from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from outreach import (approve, autosend, check, day, db, finder, llm, mark, read, resume, run, status,
                      write)
from outreach.config import KEY_FIELDS, ROOT, ConfigError, load_profile, load_settings
from outreach import settings_edit, setup_check
from outreach.dashboard import settings_pages
from outreach.log import LOCAL, local_text, log
from outreach.strategy import StrategyError, _todo, check_link, load_strategy, profile_version

HOST, PORT = "127.0.0.1", 8765          # fixed in code on purpose: never read from settings
OWN_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
OWN_ORIGINS = {f"http://{h}" for h in OWN_HOSTS}
HERE = Path(__file__).parent
# Companies page: what a company with no reason yet is waiting for.
WAITING = {"new": "Not checked yet", "cleaned": "Website not read yet",
           "read": "Website read. Waiting for the AI score",
           "scouted": "Scored. Waiting for a contact",
           "has_contact": "Contact found. Waiting for the mail"}
CSP = "default-src 'self'; frame-ancestors 'none'"
mimetypes.add_type("text/javascript", ".js")   # Windows can say text/plain: a module would not load


BAD_FILE = (ConfigError, yaml.YAMLError)       # their text says which file and what to do


@dataclass
class Paths:
    root: Path
    out: Path

    @property
    def profile(self): return self.root / "private" / "profile.yaml"
    @property
    def strategy(self): return self.root / "private" / "strategy.yaml"
    @property
    def resumes(self): return self.root / "private" / "resumes"
    @property
    def profile_backups(self): return self.root / "private" / "profile.backups"
    @property
    def strategy_backups(self): return self.root / "private" / "strategy.backups"
    @property
    def sent_log(self): return self.root / "private" / "sent_log.csv"
    @property
    def lock(self): return self.out / "run.lock"
    @property
    def snapshot(self): return self.out / "refresh-snapshot"


def _is_http(url) -> bool:
    return isinstance(url, str) and url.lower().startswith(("http://", "https://"))


def real_refresh_deps(paths: Paths) -> Callable:
    """What the refresh needs, built from the real files (tests give their own)."""
    def build(s, conn) -> resume.RefreshDeps:
        from outreach import contact, pitches
        pt = pitches.load_pitches(paths.root / "private" / "pitches.yaml")
        samples = write.load_samples(paths.root)
        clients = llm.agent_providers(s, conn)
        return resume.RefreshDeps(
            client=llm.make_provider(s, conn), scout_client=clients["scout"], budget=llm.Budget(s.max_tokens_per_run),
            profile_path=paths.profile, strategy_path=paths.strategy,
            strategy_backups=paths.strategy_backups, scout_model=s.scout_model,
            strategy_model=s.strategy_model, cctx=contact.load_ctx(),
            wctx_factory=lambda profile, strat: write.WriteCtx(
                profile, strat, samples, pt, s.writer_model, s.checker_model, sign=s,
                writer_client=clients["writer"], checker_client=clients["checker"]),
            contacted_path=paths.root / "private" / "contacted.csv", provider=s.scout_provider)
    return build


def create_app(get_settings: Callable = load_settings, root: Path = ROOT,
               ctx_builder: Callable | None = None, run_steps: Callable | None = None,
               ai_factory: Callable | None = None, refresh_deps: Callable | None = None,
               clock: Callable[[], datetime] = lambda: datetime.now(LOCAL),
               check_link: Callable = check_link, windows=None,
               find_companies: Callable = finder.find,
               popen: Callable | None = None) -> FastAPI:
    """get_settings, ctx_builder, run_steps, ai_factory and refresh_deps can be replaced
    (tests give fakes and a temporary folder); the defaults are the real ones."""
    s0 = get_settings()
    paths = Paths(Path(root), Path(s0.db_path).parent)
    windows = windows or autosend.Windows(paths.root)
    ctx_builder = ctx_builder or (lambda s, c: run.build_ctx(s, c, with_client=True))
    ai_factory = ai_factory or (lambda s, c: llm.make_provider(s, c))
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    templates = Jinja2Templates(directory=HERE / "templates")   # autoescape is on for .html
    templates.env.tests["http"] = _is_http
    refresh_deps = refresh_deps or real_refresh_deps(paths)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    init = db.connect(s0.db_path)
    db.init_db(init)
    init.close()

    state = app.state
    state.run = run.RunState()
    state.run_lock = threading.Lock()
    state.refresh = resume.RefreshState()
    state.pending = None            # the resume review waiting for Save (in memory: lost on restart)
    state.saved = None              # what the last Save did (for the token estimate, Undo)
    state.paths = paths

    # ------------------------------------------------------------ security
    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.headers.get("host", "") not in OWN_HOSTS:
            return PlainTextResponse("bad host", status_code=400)
        if request.method not in ("GET", "HEAD"):
            h = request.headers
            site = h.get("sec-fetch-site")
            same = site == "same-origin" if site else h.get("origin") in OWN_ORIGINS
            if h.get("hx-request") != "true" or not same:
                return PlainTextResponse("refused: not from this page", status_code=403)
        resp = await call_next(request)
        resp.headers["Content-Security-Policy"] = CSP
        resp.headers["X-Content-Type-Options"] = "nosniff"
        return resp

    async def plain_error(request: Request, e: Exception):
        """A file that cannot be read: one sentence that names it, with PAUSE still there."""
        text = f"This page cannot be shown. {e}" if isinstance(e, BAD_FILE) else \
            f"This did not work ({type(e).__name__}: {e}). Try again."
        if request.headers.get("hx-request") == "true":
            return msg(request, text, True)
        return templates.TemplateResponse(request, "problem.html", {
            "text": text, "db_ok": not isinstance(e, sqlite3.Error)}, status_code=500)
    for kind in (*BAD_FILE, sqlite3.Error, OSError):
        app.add_exception_handler(kind, plain_error)

    @app.get("/favicon.ico")
    async def favicon():
        return Response(status_code=204)      # no icon: stops a 404 line in the browser console

    # ------------------------------------------------------------ helpers
    def conn_of() -> sqlite3.Connection:
        return db.connect(get_settings().db_path)

    def version_of():
        try:
            p = load_profile(paths.profile)
            return profile_version(p, load_strategy(paths.strategy, p))
        except (StrategyError, FileNotFoundError, yaml.YAMLError):
            return None

    def rules_of() -> tuple[str, set[str], list[str]]:
        """(version, links, never-mention list) for approve and edit. If a file cannot be read a
        check would be skipped, so the button is refused instead."""
        try:
            p = load_profile(paths.profile)
            strat = load_strategy(paths.strategy, p)
            return (profile_version(p, strat), write.code_links(p, strat, get_settings()),
                    check.never_list(p))
        except (StrategyError, OSError, yaml.YAMLError, ValueError, TypeError, AttributeError) as e:
            raise approve.Refused("private/profile.yaml or private/strategy.yaml cannot be read, so "
                                  f"this mail cannot be checked: nothing was changed ({e})") from e

    def groq_left(s, now: datetime) -> int | None:
        """Groq tokens left in the rolling 24 hours (the same count llm.Limiter uses), or None
        when no step uses Groq. Reads the shared usage file; never creates it."""
        if "groq" not in (s.llm_provider, s.scout_provider, s.writer_provider, s.checker_provider):
            return None
        used = 0
        if Path(s.usage_db_path).exists():
            u = llm.usage_db(s.usage_db_path)
            try:
                used = u.execute("SELECT COALESCE(SUM(tokens), 0) FROM llm_usage WHERE provider = "
                                 "'groq' AND at > ?", (now.timestamp() - 86_400,)).fetchone()[0]
            finally:
                u.close()
        return max(s.groq_tpd - used, 0)

    def todo_count(v) -> int:
        if isinstance(v, dict):
            return sum(todo_count(x) for x in v.values())
        if isinstance(v, (list, tuple)):
            return sum(todo_count(x) for x in v)
        return int(_todo(v))

    def page(request: Request, conn, name: str, active: str = "", status_code: int = 200,
             **data) -> HTMLResponse:
        """Every full page and the pause bar get the top-bar numbers and the sidebar counts."""
        s, now = get_settings(), clock()
        rep = data.pop("rep", None) or status.report(conn, s, now, version_of())
        try:
            todos = todo_count(load_profile(paths.profile))
        except (FileNotFoundError, yaml.YAMLError):
            todos = 0
        nav = {"home": len(rep["reply_today"]) + len(rep["stuck"]),
               "review": rep["mails"].get("passed", 0), "companies": sum(rep["stages"].values()),
               "profile": todos, "results": rep["rates"]["sent"]}
        top = {"sent_today": rep["sent_today"], "limit": rep["limit"], "groq_left": groq_left(s, now)}
        return templates.TemplateResponse(request, name, {
            "active": active, "mode": s.mode, "pause": db.pause_reason(conn, s),
            "env_pause": s.pause, "setup_left": len(setup_check.missing(s, paths.root)), "rep": rep, "nav": nav, "top": top, **data},
            status_code=status_code)

    def msg(request, text: str, bad: bool = False) -> HTMLResponse:
        return templates.TemplateResponse(request, "_msg.html", {"text": text, "bad": bad})

    def refreshing() -> str | None:
        """A refresh that fails puts the old database and profile back, so a change made while it
        runs would be lost: refused with this text. PAUSE always works (resume.refresh keeps it)."""
        if state.run.running and state.refresh.step not in ("idle", "done", "failed"):
            return "A refresh is running: nothing was changed. Try again when it ends."
        return None

    # ------------------------------------------------------------ pause (every screen)
    @app.post("/pause")
    async def pause(request: Request):
        try:
            conn = conn_of()
        except ConfigError:             # .env cannot be read: PAUSE works all the same
            conn = db.connect(s0.db_path)
        try:
            db.set_pause(conn, "paused from dashboard")
            log("pause", path=s0.log_path, by="dashboard")
            try:
                return page(request, conn, "_pause.html")
            except BAD_FILE as e:
                return msg(request, f"PAUSED: nothing is sent. {e}")
        finally:
            conn.close()

    @app.post("/unpause")
    async def unpause(request: Request):
        conn = conn_of()
        try:
            s = get_settings()
            if not s.pause and not refreshing():   # PAUSE=true in .env cannot be cleared here
                db.clear_pause(conn)
                log("unpause", path=s.log_path, by="dashboard")
            return page(request, conn, "_pause.html")
        finally:
            conn.close()

    # ------------------------------------------------------------ Home
    @app.get("/", response_class=HTMLResponse)
    async def home(request: Request):
        if not paths.profile.exists():
            return RedirectResponse("/setup")               # the first start
        conn, s = conn_of(), get_settings()
        try:
            rep = status.report(conn, s, clock(), version_of())
            try:
                fields = [(f.name, f.resume_link) for f in load_strategy(
                    paths.strategy, load_profile(paths.profile)).fields]
            except (StrategyError, FileNotFoundError, yaml.YAMLError):
                fields = []
            keys = {k: getattr(s, k) is not None for k in KEY_FIELDS}     # set / missing only
            keys["gmail_login"] = Path(s.gmail_token_file).exists()
            return page(request, conn, "home.html", "home", title="Home", rep=rep, keys=keys,
                        fields=fields, summary=run.summary(conn), run=state.run,
                        refresh=state.refresh,
                        lock=db.lock_held(paths.lock), pending=state.pending is not None,
                        find_problem=find_problem())
        finally:
            conn.close()

    # ------------------------------------------------------------ Run today
    def _job(kind: str, only: int | None = None):
        """Runs in a thread with its own connection. However it ends: the page says why, the log
        has it, out/run.lock is free and the buttons work again."""
        day_job = kind in ("run", "find")
        s = conn = None
        try:
            s = get_settings()
            conn = db.connect(s.db_path)
            if kind == "run":
                _day(s, conn)
            elif kind == "find":
                _find(s, conn)
            else:
                _refresh(s, conn, kind, only)
        except Exception as e:
            why = f"{type(e).__name__}: {e}"
            if day_job:
                state.run.step, state.run.last_error = "error", why
                state.run.result = "Could not start."
            else:
                state.refresh.step, state.refresh.error = "failed", why
        finally:
            try:
                if conn is not None:
                    conn.close()
                if s is not None:
                    st = state.run if day_job else state.refresh
                    log({"run": "day", "find": "find"}.get(kind, "refresh"), path=s.log_path,
                        step=st.step, **({"result": st.result, "error": st.last_error} if day_job
                                         else {"error": st.error}))
            finally:
                try:
                    db.unlock(paths.lock)
                finally:
                    state.run.running = False

    def _day(s, conn) -> None:
        try:
            ctx = ctx_builder(s, conn)
        except Exception as e:
            gone = setup_check.missing(s, paths.root)
            todo = [label for k, label in setup_check.STEPS
                    if k in gone and k not in ("gmail", "resume_link")]
            state.run.step, state.run.result = "error", "Could not start."
            state.run.last_error = (f"finish Setup first: {', '.join(todo)}" if todo
                                    else f"{type(e).__name__}: {e}")
            return
        run.run_today(conn, ctx, state.run, paths.out, clock(),
                      pause_check=lambda: db.pause_reason(conn, get_settings()),
                      steps=run_steps or day.make(s, paths.root, state.run.notes, clock()))

    def _refresh(s, conn, kind: str, only: int | None) -> None:
        try:
            deps = refresh_deps(s, conn)
        except Exception as e:
            state.refresh.step = "failed"
            state.refresh.error = f"Nothing was changed. {type(e).__name__}: {e}"
            return
        deps.keep_strategy = deps.keep_strategy or kind == "refresh_keep"
        if only is not None:
            deps.only = frozenset({only})
        resume.refresh(conn, deps, state.refresh, paths.snapshot)

    def _recover() -> None:
        """A refresh that was cut off (window closed, power cut) is put back at the next start."""
        if not db.acquire_lock(paths.lock, clock()):
            return                          # another program works now: it is not cut off
        conn = conn_of()
        try:
            if why := resume.recover(conn, paths.snapshot, paths.profile, paths.strategy):
                state.refresh.step, state.refresh.error = "failed", why
                log("refresh_recovered", path=s0.log_path, result=why)
        except (OSError, sqlite3.Error) as e:
            state.refresh.step = "failed"
            state.refresh.error = f"An unfinished refresh could not be put back: {e}"
        finally:
            conn.close()
            db.unlock(paths.lock)
    _recover()

    def _find(s, conn) -> None:
        def should_stop() -> str | None:
            db.touch_lock(paths.lock)
            if state.run.stop.is_set():
                return "you pressed Stop"
            why = db.pause_reason(conn, get_settings())
            return f"paused: {why}" if why else None

        def progress(n: int) -> None:
            state.run.done = n
        try:
            state.run.result = find_companies(
                paths.root, paths.out, load_strategy(paths.strategy, load_profile(paths.profile)),
                s.region, clock(), should_stop, progress)
            state.run.step = "done"
        except (finder.Refused, StrategyError, OSError, yaml.YAMLError) as e:
            state.run.step, state.run.result = "done", f"Not started: {e}"
        except Exception as e:
            state.run.step, state.run.last_error = "error", f"{type(e).__name__}: {e}"
            state.run.result = "Stopped by an error."

    def start(kind: str, only: int | None = None) -> str | None:
        """Why it cannot start, or None. One job at a time, here and in the terminal (lock)."""
        with state.run_lock:
            if state.run.running:
                return "A run is already going."
            if not db.acquire_lock(paths.lock, clock()):
                return "Another run is going (out/run.lock), maybe in the terminal. Wait until it ends."
            state.run.running = True
            state.run.stop.clear()
            if kind in ("run", "find"):
                state.run.step = "inbox" if kind == "run" else "maps"
                state.run.done = state.run.total = 0
                state.run.result = state.run.last_error = None
                state.run.notes.clear()
            else:
                state.refresh.step, state.refresh.error, state.refresh.summary = "strategy", None, {}
            state.thread = threading.Thread(target=_job, args=(kind, only), daemon=True)
            state.thread.start()
        return None

    def find_problem() -> str | None:
        return finder.problem(paths.out, paths.root / "tools" / "gmaps.exe",
                              get_settings().region, clock())

    def run_panel(request: Request, note: str | None = None):
        return templates.TemplateResponse(request, "_run.html", {
            "run": state.run, "note": note, "lock": db.lock_held(paths.lock),
            "refresh": state.refresh, "find_problem": find_problem()})

    @app.post("/run")
    async def run_today(request: Request):
        return run_panel(request, start("run"))

    @app.post("/find")
    async def find_now(request: Request):
        return run_panel(request, find_problem() or start("find"))

    # ------------------------------------------------------------ Auto-send, start with Windows
    def windows_panel(request: Request, note: str | None = None):
        s, task, last = get_settings(), None, None
        try:
            task = windows.status()
        except (autosend.TaskError, OSError, subprocess.SubprocessError) as e:
            note = note or str(e)
        try:
            last = json.loads((paths.out / "last_send.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        return templates.TemplateResponse(request, "_windows.html", {
            "s": s, "task": task, "last": last, "note": note,
            "at": autosend.start_at(s, clock()), "startup": windows.starts_with_windows(),
            "missing": setup_check.missing(s, paths.root)})

    @app.get("/windows")
    def windows_get(request: Request):              # plain def: it waits for PowerShell
        return windows_panel(request)

    @app.post("/windows/{what}/{to}")
    def windows_set(request: Request, what: str, to: str):
        s, note = get_settings(), None
        try:
            if (what, to) == ("autosend", "on"):
                if gone := setup_check.missing(s, paths.root):
                    raise autosend.TaskError("finish the setup first: " + "; ".join(gone.values()))
                windows.on(s, clock())
            elif (what, to) == ("autosend", "off"):
                windows.off()
            elif what == "startup" and to in ("on", "off"):
                windows.set_startup(to == "on")
            else:
                return PlainTextResponse("not found", status_code=404)
            log("windows", path=s.log_path, what=what, to=to)
        except (autosend.TaskError, settings_edit.Refused, OSError, subprocess.SubprocessError) as e:
            note = str(e)
        return windows_panel(request, note)

    @app.post("/run/stop")
    async def run_stop(request: Request):
        state.run.stop.set()
        return run_panel(request)

    @app.get("/run/status")
    async def run_status(request: Request):
        return run_panel(request)

    # ------------------------------------------------------------ Review mails
    def review_ctx(conn, n: int = 0, note: str | None = None, bad=False,
                   edit_id: int | None = None, show_id: int | None = None,
                   typed: str | None = None, reason: str = "") -> dict:
        """typed, reason: what the user wrote in a form that was refused: shown again."""
        items = approve.queue(conn)
        n = min(max(n, 0), max(len(items) - 1, 0))
        m = items[n] if items else None
        if show_id is not None:                      # show this mail again (after an edit)
            m = approve.load(conn, show_id) or m
            n = next((i for i, x in enumerate(items) if x["id"] == m["id"]), n) if m else n
        if edit_id is not None:
            m = approve.load(conn, edit_id) or m
        facts, used = approve.facts_of(conn, m) if m else ([], None)
        info = {}
        if m:
            m["red"] = [w for w in m["warning_list"] if w.startswith("RED")]
            m["warning_list"] = m["red"] + [w for w in m["warning_list"] if w not in m["red"]]
            info = proof_of(conn, m)
        version = version_of()
        stale = bool(m and version and m["kind"] == "first" and m["status"] in db.UNSENT
                     and m["profile_version"] != version)
        approved = [approve.load(conn, r["id"]) for r in conn.execute(
            "SELECT id FROM mails WHERE status = 'approved' ORDER BY id")]
        return {"m": m, "n": n, "total": len(items), "facts": facts, "used": used, "note": note,
                "bad": bad, "editing": edit_id is not None, "approved": approved, "info": info,
                "stale": stale, "run": state.run, "refresh": state.refresh,
                "typed": typed is not None, "reason": reason,
                "edit_text": (typed if typed is not None else approve.edit_text(m))
                if m and edit_id is not None else ""}

    def proof_of(conn, m: dict) -> dict:
        """The field, project and pitch sentence behind a mail (shown in the proof panel)."""
        def loads(text):
            try:
                return json.loads(text or "null")
            except ValueError:
                return None
        scout = loads(conn.execute("SELECT scout_json FROM companies WHERE id = ?",
                                   (m["company_id"],)).fetchone()[0])
        scout = scout if isinstance(scout, dict) else {}
        claims = loads(m["claims_json"])
        pitch = next((p.get("text") for p in claims if isinstance(p, dict)
                      and p.get("part") in ("my_pitch", "pitch")), None) if isinstance(claims, list) else None
        return {"field": scout.get("best_field"), "project": scout.get("best_project"),
                "why": scout.get("match_reason"), "pitch": pitch}

    def review_panel(request: Request, conn, *a, **kw):
        return templates.TemplateResponse(request, "_review.html", review_ctx(conn, *a, **kw))

    @app.get("/review", response_class=HTMLResponse)
    async def review(request: Request, n: int = 0):
        conn = conn_of()
        try:
            return page(request, conn, "review.html", "review", title="Review mails",
                        **review_ctx(conn, n))
        finally:
            conn.close()

    async def _act(request: Request, mail_id: int, fn: Callable, ok: str, edit_back=False,
                   stay=False):
        """After approve or reject the mail leaves the queue, so the same position (?n=) is the
        next mail. After an edit the same mail is shown again, with its new warnings."""
        conn = conn_of()
        try:
            note, bad = ok, False
            try:
                n = int(request.query_params.get("n", 0))
            except ValueError:
                n = 0
            form = await request.form()
            try:
                if why := refreshing():
                    raise approve.Refused(why)
                note = fn(conn, form) or ok
            except (approve.Refused, ValueError) as e:
                note, bad = str(e), True
            return review_panel(request, conn, n, note, bad,
                                edit_id=mail_id if (bad and edit_back) else None,
                                typed=str(form.get("text", "")) if (bad and edit_back) else None,
                                reason=str(form.get("reason", "")) if bad else "",
                                show_id=mail_id if (stay and not bad) or (bad and not edit_back) else None)
        finally:
            conn.close()

    @app.post("/review/{mail_id}/approve")
    async def do_approve(request: Request, mail_id: int):
        def go(conn, form):
            version, links, never = rules_of()
            approve.approve(conn, mail_id, version, red_ok=form.get("red_ok") == "yes",
                            links=links, seen=str(form.get("seen", "")), never=never)
            log("approve", path=get_settings().log_path, mail_id=mail_id, by="dashboard")
        return await _act(request, mail_id, go, "Approved. Nothing was sent.")

    @app.post("/review/{mail_id}/reject")
    async def do_reject(request: Request, mail_id: int):
        return await _act(request, mail_id, lambda c, f: approve.reject(
            c, mail_id, str(f.get("reason", ""))), "Rejected.")

    @app.post("/review/{mail_id}/rewrite")
    async def do_rewrite(request: Request, mail_id: int):
        """The same refresh as in Settings, for the company of this one mail only."""
        conn = conn_of()
        try:
            m = approve.load(conn, mail_id)
        finally:
            conn.close()
        if m is None or m["kind"] != "first" or m["status"] not in db.UNSENT \
                or m["profile_version"] == version_of():
            return msg(request, "This mail does not need to be written again.", True)
        if why := start("refresh_keep", m["company_id"]):
            return msg(request, why, True)
        return templates.TemplateResponse(request, "_refresh.html", {
            "refresh": state.refresh, "run": state.run})

    @app.get("/review/{mail_id}/edit")
    async def edit_form(request: Request, mail_id: int, n: int = 0):
        conn = conn_of()
        try:
            return review_panel(request, conn, n, edit_id=mail_id)
        finally:
            conn.close()

    @app.post("/review/{mail_id}/edit")
    async def do_edit(request: Request, mail_id: int):
        def go(conn, form):
            subject, body = approve.parse_edit(str(form.get("text", "")))
            _, links, never = rules_of()
            res = approve.apply_edit(conn, mail_id, subject, body, links, never, str(form.get("seen", "")))
            return ("Changed: approval removed, code checks run again. It needs A again."
                    if res["changed"] else "No change.")
        return await _act(request, mail_id, go, "Changed.", edit_back=True, stay=True)

    # ------------------------------------------------------------ Companies
    def _scout(row) -> dict:
        try:
            d = json.loads(row["scout_json"] or "null")
        except ValueError:
            d = None
        return d if isinstance(d, dict) else {}

    @app.get("/companies", response_class=HTMLResponse)
    async def companies(request: Request, q: str = "", stage: str = ""):
        conn = conn_of()
        try:
            rows = []
            for r in conn.execute(
                    "SELECT c.*, k.name AS contact_name, k.email AS contact_email FROM companies c "
                    "LEFT JOIN contacts k ON k.id = (SELECT id FROM contacts WHERE company_id = c.id "
                    "ORDER BY rank LIMIT 1) WHERE (? = '' OR c.stage = ?) AND (? = '' OR c.name "
                    "LIKE ? OR c.domain LIKE ?) ORDER BY c.id DESC LIMIT 1000",
                    (stage, stage, q, f"%{q}%", f"%{q}%")):
                sc = _scout(r)
                rows.append({**dict(r), "field": sc.get("best_field"),
                             "why": r["reason"] or sc.get("match_reason") or WAITING.get(r["stage"])})
            return page(request, conn, "companies.html", "companies", title="Companies",
                        rows=rows, q=q, stage=stage, stages=run.STAGES,
                        unread=len(read.unread_ids(conn)))
        finally:
            conn.close()

    @app.post("/companies/read-again")
    async def read_again(request: Request):
        if why := refreshing():
            return msg(request, why, True)
        conn = conn_of()
        try:
            ids = read.unread_ids(conn)
            for cid in ids:
                db.release(conn, cid, "cleaned", "read the website again")
            log("read_again", path=get_settings().log_path, companies=len(ids), by="dashboard")
            return msg(request, f"{len(ids)} websites will be read again. Go to Home and press "
                                "Start my day.")
        finally:
            conn.close()

    @app.get("/companies/{cid}/panel", response_class=HTMLResponse)
    async def company_panel(request: Request, cid: int):
        conn = conn_of()
        try:
            c = conn.execute("SELECT * FROM companies WHERE id = ?", (cid,)).fetchone()
            if c is None:
                return msg(request, "That company was not found.", True)
            q = lambda sql: conn.execute(sql, (cid,)).fetchall()      # noqa: E731
            return templates.TemplateResponse(request, "_company.html", {
                "c": c, "field": _scout(c).get("best_field"), "n_pages": q(
                    "SELECT COUNT(*) FROM pages WHERE company_id = ?")[0][0],
                "contacts": q("SELECT name, role, email, source_url FROM contacts WHERE company_id "
                              "= ? ORDER BY rank"),
                "sentences": q("SELECT url, text FROM sentences WHERE company_id = ? ORDER BY "
                               "score DESC LIMIT 5"),
                "facts": q("SELECT quote, url FROM facts WHERE company_id = ?"),
                "mails": q("SELECT m.id, m.kind, m.status, m.subject, m.body FROM mails m JOIN "
                           "contacts k ON k.id = m.contact_id WHERE k.company_id = ? ORDER BY m.id"),
                "to_stages": sorted(db.RELEASE_TO)})
        finally:
            conn.close()

    @app.post("/companies/{cid}/release")
    async def release(request: Request, cid: int):
        form = await request.form()
        if why := refreshing():
            return msg(request, why, True)
        conn = conn_of()
        try:
            try:
                db.release(conn, cid, str(form.get("to_stage", "")), str(form.get("note", "")))
                log("release", path=get_settings().log_path, company_id=cid, by="dashboard")
                return msg(request, f"Company {cid} released.")
            except ValueError as e:
                return msg(request, str(e), True)
        finally:
            conn.close()

    @app.post("/companies/{cid}/mark")
    async def do_mark(request: Request, cid: int):
        form = await request.form()
        if why := refreshing():
            return msg(request, why, True)
        conn = conn_of()
        try:
            try:
                res = mark.mark(conn, str(form.get("kind", "")), cid, str(form.get("note", "")))
                log("mark", path=get_settings().log_path, company_id=cid, by="dashboard", **res)
                return msg(request, f"Marked. {res['cancelled']} unsent mails cancelled."
                           + (f" PAUSED: {res['paused']}" if res["paused"] else ""))
            except ValueError as e:
                return msg(request, str(e), True)
        finally:
            conn.close()

    @app.post("/companies/{cid}/answered")
    async def answered(request: Request, cid: int):
        if why := refreshing():
            return msg(request, why, True)
        conn = conn_of()
        try:
            try:
                mark.answered(conn, cid)
                return msg(request, "Marked as answered.")
            except ValueError as e:
                return msg(request, str(e), True)
        finally:
            conn.close()

    @app.post("/mails/{mail_id}/stuck")
    async def stuck(request: Request, mail_id: int):
        form = await request.form()
        if why := refreshing():
            return msg(request, why, True)
        conn = conn_of()
        try:
            try:
                r = mark.resolve(conn, mail_id, form.get("result") == "was-sent", paths.sent_log)
                return msg(request, f"Mail {mail_id}: {r}.")
            except (ValueError, OSError) as e:
                return msg(request, str(e), True)
        finally:
            conn.close()

    # ------------------------------------------------------------ My profile, Results
    @app.get("/profile", response_class=HTMLResponse)
    async def profile(request: Request):
        conn = conn_of()
        try:
            try:
                data = load_profile(paths.profile)
            except (FileNotFoundError, yaml.YAMLError) as e:
                data = {"problem": f"{type(e).__name__}"}
            return page(request, conn, "profile.html", "profile", title="My profile", data=data,
                        todo=_todo)
        finally:
            conn.close()

    @app.get("/results", response_class=HTMLResponse)
    async def results(request: Request):
        conn, s = conn_of(), get_settings()
        try:
            rep = status.report(conn, s, clock(), version_of())
            tokens = conn.execute(
                "SELECT agent, COUNT(*) AS calls, COALESCE(SUM(input_tokens), 0) AS i, "
                "COALESCE(SUM(output_tokens), 0) AS o FROM llm_calls GROUP BY agent").fetchall()
            replies = [{**r, "at": local_text(r["at"])} for r in conn.execute(
                "SELECT e.company_id, c.name AS company, e.type, e.at, e.note FROM events e JOIN "
                "companies c ON c.id = e.company_id WHERE e.type IN ('reply', 'no') "
                "ORDER BY e.at DESC, e.id DESC LIMIT 50")]
            waiting = {r["company_id"] for r in rep["reply_today"]}
            return page(request, conn, "results.html", "results", title="Results", rep=rep,
                        tokens=tokens, replies=replies, waiting=waiting)
        finally:
            conn.close()

    # ------------------------------------------------------------ Resume upload (Home, 3.10)
    @app.post("/resume/upload")
    async def upload(request: Request):
        size = request.headers.get("content-length")
        if size is None or not size.isdigit() or int(size) > resume.MAX_BYTES + 65_536:
            return msg(request, "The file is over 5 MB (or has no size).", True)   # nothing read
        form = await request.form(max_files=1, max_fields=5)
        up = form.get("file")
        if up is None or isinstance(up, str):
            return msg(request, "Choose a PDF file first.", True)
        data = await up.read(resume.MAX_BYTES + 1)
        return await run_in_threadpool(read_resume, request, data)

    def read_resume(request: Request, data: bytes):      # in a thread: the AI can take minutes
        conn, s = conn_of(), get_settings()
        try:
            try:
                path = resume.save_upload(data, paths.resumes, clock())
                text = resume.text_of(path)
            except resume.Refused as e:
                return msg(request, str(e), True)
            profile_now = load_profile(paths.profile)
            lines = resume.clean_text(text)
            try:
                items = resume.suggest(ai_factory(s, conn), lines, profile_now,
                                       llm.Budget(s.max_tokens_per_run), s.strategy_model)
            except db.Stop as e:
                return msg(request, f"The AI stopped: {e}. The file is saved: {path.name}.", True)
            kept, dropped = resume.check_all(items, lines, profile_now)
            kept += resume.code_only_changes(resume.private_details(text), profile_now)
            state.pending = {"file": path.name, "changes": kept, "dropped": len(dropped),
                             "missing": resume.missing(profile_now, text)}
            state.saved = None
            log("resume_upload", path=s.log_path, file=path.name, suggested=len(items),
                kept=len(kept))
            return Response(status_code=200, headers={"HX-Redirect": "/resume"})
        finally:
            conn.close()

    @app.get("/resume", response_class=HTMLResponse)
    async def resume_page(request: Request):
        conn = conn_of()
        try:
            return page(request, conn, "resume.html", "home", pending=state.pending,
                        saved=state.saved, refresh=state.refresh, run=state.run,
                        counts=resume.counts(conn) if state.saved else None,
                        can_undo=resume.can_undo(paths.profile, paths.profile_backups))
        finally:
            conn.close()

    def sign_again(conn, before: dict) -> None:
        """A changed name, phone or link: the unsent mails get the new signature, by code."""
        now, s = load_profile(paths.profile), get_settings()
        if write.signature(now, s) != write.signature(before, s):
            approve.resign(conn, now, s)

    @app.post("/resume/save")
    async def resume_save(request: Request):
        form, pend = await request.form(), state.pending
        if why := refreshing():
            return msg(request, why, True)
        if pend is None:
            return msg(request, "Nothing to save: upload a resume first.", True)
        ticked = set(form.getlist("take"))
        changes = [c for c in pend["changes"] if c["id"] in ticked]
        removals = [m for m in pend["missing"] if form.get(m["id"]) == "remove"]   # Keep = default
        conn = conn_of()
        try:
            try:
                before = load_profile(paths.profile)
                backup = resume.save(paths.profile, changes, removals, paths.profile_backups,
                                     clock())
            except resume.Refused as e:
                return msg(request, str(e), True)
            n = resume.unapprove_mails(conn, changes, removals, before, backup.name)
            sign_again(conn, before)
            state.saved = {"changes": len(changes), "removed": len(removals), "backup": backup.name,
                           "unapproved": n}
            state.pending = None
            log("resume_save", path=get_settings().log_path, **state.saved)
            return Response(status_code=200, headers={"HX-Redirect": "/resume"})
        finally:
            conn.close()

    @app.post("/resume/undo")
    async def resume_undo(request: Request):
        if why := refreshing():
            return msg(request, why, True)
        try:
            before = load_profile(paths.profile)
            back = resume.undo(paths.profile, paths.profile_backups)
        except resume.Refused as e:
            return msg(request, str(e), True)
        state.saved = None
        conn = conn_of()
        try:
            resume.undo_mails(conn, back.name)
            sign_again(conn, before)
        finally:
            conn.close()
        return msg(request, f"Profile put back from {back.name}. Mails that lost their approval "
                            "wait in Review mails.")

    @app.post("/resume/refresh")
    async def resume_refresh(request: Request):
        form = await request.form()
        if form.get("yes") != "yes":
            return msg(request, "Nothing started: press Yes to refresh.", True)
        why = start("refresh")
        return msg(request, why or "Refresh started.", bool(why))

    @app.get("/resume/status")
    async def resume_status(request: Request):
        return templates.TemplateResponse(request, "_refresh.html", {
            "refresh": state.refresh, "run": state.run})

    settings_pages.add(app, templates=templates, paths=paths, page=page, msg=msg, conn_of=conn_of,
                       get_settings=get_settings, clock=clock, start=start, check_link=check_link, windows=windows,
                       ai_factory=ai_factory, popen=popen)
    return app
