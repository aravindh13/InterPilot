"""The Settings pages: forms only. Every rule, check, backup and Undo is in settings_edit.py."""

import sqlite3
from types import SimpleNamespace
from zoneinfo import available_timezones

import yaml
from fastapi import Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from outreach import (approve, autosend, db, llm, pitches, resume, setup_check, setup_wizard,
                      write)
from outreach import settings_edit as edit
from outreach.config import SEND_LIMITS, load_profile
from outreach.log import log
from outreach.strategy import StrategyError, load_strategy, profile_version

TABS = [("profile", "Profile"), ("projects", "Projects and jobs"), ("pitches", "Pitches"),
        ("targets", "Targets"), ("sending", "Sending"), ("ai", "AI")]


def add(app, *, templates, paths, page, msg, conn_of, get_settings, clock, start, check_link, windows, ai_factory, popen):
    root, state = paths.root, app.state
    state.flash = None          # what the last save did: shown once, on the next page

    def snapshot():
        """What a save can change for mails: signature, resume links, profile version."""
        s, p, st = get_settings(), {}, None
        try:
            p = load_profile(paths.profile)
            st = load_strategy(paths.strategy, p)
        except (OSError, yaml.YAMLError, StrategyError):
            pass
        return SimpleNamespace(settings=s, profile=p, strategy=st, sign=write.signature(p, s),
                               links={f.id: f.resume_link for f in st.fields} if st else {},
                               version=profile_version(p, st) if st else None)

    def after(before, text: str, notes=()) -> None:
        """Unsent mails follow by code (no AI). Then the page offers a refresh if it is needed."""
        now, lines, conn = snapshot(), [text], conn_of()
        try:
            if now.sign != before.sign:
                r = approve.resign(conn, now.profile, now.settings)
                lines.append(f"{r['updated']} unsent mails got the new signature, "
                             f"{r['approval_removed']} of them need your approval again.")
                if r["by_hand"]:
                    lines.append("Changed by hand and left alone: mail "
                                 + ", ".join(map(str, r["by_hand"])) + ".")
            if now.strategy and now.links != before.links:
                r = approve.relink(conn, now.strategy)
                lines.append(f"{r['updated']} unsent mails got the new resume link, "
                             f"{r['approval_removed']} of them need your approval again.")
            a, b = before.settings, now.settings
            if b.auto_send and (a.time_zone, a.send_start, a.send_end) != (
                    b.time_zone, b.send_start, b.send_end):
                try:
                    windows.on(b, clock())              # the task starts at the new time
                    lines.append("The Auto-send task has the new time.")
                except (autosend.TaskError, OSError) as e:
                    lines.append(f"The Auto-send task still has the old time: {e}")
            lines += [f"The link for {x}" for x in write.signature_problems(now.profile, now.settings)]
            counts = resume.counts(conn) if now.version != before.version and now.version else None
            if counts and not (counts["companies"] or counts["mails"]):
                counts = None
            state.flash = {"lines": lines, "notes": list(notes), "counts": counts}
        finally:
            conn.close()

    async def save(request: Request, tab: str, build, what: str, look=lambda: []):
        """look: more notes, asked for after the save (it worked, but something is not ready)."""
        form = {k: str(v) for k, v in (await request.form()).items()}

        def work():
            before = snapshot()
            new = build(form)
            notes = [*edit.commit(root, paths.lock, new, clock(), what), *look()]
            try:
                after(before, f"Saved: {what}.", notes)
            except (sqlite3.Error, OSError) as e:       # the files are saved already
                state.flash = {"lines": [f"Saved: {what}.", "But the unsent mails were not updated "
                                         f"({e}). The next Start my day updates the signature; for a "
                                         "new resume link, save it again."],
                               "notes": list(notes), "counts": None}
        try:
            await run_in_threadpool(work)
        except edit.Refused as e:
            return msg(request, f"Not saved. {e}", True)
        log("settings_save", path=get_settings().log_path, what=what)      # never a value
        return Response(status_code=200, headers={
            "HX-Redirect": "/setup" if tab == "setup" else f"/settings/{tab}"})

    # ------------------------------------------------------------ pages
    @app.get("/settings")
    async def settings_home():
        return RedirectResponse("/settings/profile")

    def data_for(tab: str) -> dict:
        s = get_settings()
        if tab == "profile":
            p = edit.load(root, "profile")
            edu = [(f"education_{n}", lab, k) for n, lab, k in edit.EDUCATION]
            ev = edit.values(p.get("education"), edit.EDUCATION)
            return {"base": edit.base_of(root, "profile"), "basics": edit.BASICS,
                    "private": edit.PRIVATE, "education": edu,
                    "v": {**edit.values(p, edit.BASICS), **edit.values(p.get("code_only"), edit.PRIVATE),
                          **{f"education_{k}": v for k, v in ev.items()}},
                    "dnc": p.get("do_not_contact") or []}
        if tab == "projects":
            p = edit.load(root, "profile")
            return {"base": edit.base_of(root, "profile", "strategy", "pitches"),
                    "sections": [(sec, spec, [(str(i.get(key)), edit.values(i, spec))
                                              for i in p.get(sec) or []])
                                 for sec, (spec, key) in edit.ITEMS.items()]}
        if tab == "pitches":
            pt, p = edit.load(root, "pitches"), load_profile(paths.profile)
            rows = []
            for section, (_, key) in edit.ITEMS.items():
                for it in p.get(section) or []:
                    name = str(it.get(key))
                    k = edit._pitch_key(pt, name)
                    text = str(pt["pitches"][k] or "") if k else ""
                    text = "" if text.upper().startswith("TODO") else text
                    rows.append({"name": name, "text": text, "status": it.get("status") or "not set",
                                 "why": edit.pitch_state(root, name, text) if text else None,
                                 "verb": (pitches.status_verb(it.get("status")) or ("", ""))[1]})
            qs = [str(q) for q in pt.get("questions") or []] + ["", "", ""]
            return {"base": edit.base_of(root, "pitches"), "rows": rows,
                    "about": str(pt.get("about_me") or ""), "qs": qs[:3]}
        if tab == "targets":
            st, p = edit.load(root, "strategy"), load_profile(paths.profile)
            return {"base": edit.base_of(root, "strategy", "profile"),
                    "env_base": edit.base_of(root, "env"), "spec": edit.FIELD,
                    "fields": [(f["id"], str(f.get("name")), edit.field_values(f))
                               for f in st.get("fields") or []],
                    "names": {sec: [str(i.get(key)) for i in p.get(sec) or []]
                              for sec, (_, key) in edit.ITEMS.items()},
                    "skills": p.get("skills") or []}
        if tab == "ai":
            raw = edit.env_values(root)
            return {"base": edit.base_of(root, "env"), "providers": edit.PROVIDERS, "raw": raw,
                    "agents": [("Scout", "SCOUT_PROVIDER", "SCOUT_MODEL", s.scout_provider,
                                "scores the companies"),
                               ("Writer", "WRITER_PROVIDER", "WRITER_MODEL", s.writer_provider,
                                "writes the company part of a mail"),
                               ("Checker", "CHECKER_PROVIDER", "CHECKER_MODEL", s.checker_provider,
                                "checks every mail"),
                               ("Strategy and resume", "LLM_PROVIDER", "STRATEGY_MODEL",
                                s.llm_provider, "suggests target fields and profile changes")],
                    "keys": [(k, getattr(s, a) is not None) for k, a in edit.KEYS.items()]}
        return {"base": edit.base_of(root, "env"), "limits": SEND_LIMITS,
                "zones": sorted(available_timezones()), "zone_note": autosend.zone_note(s, clock()), "locked": edit.LOCKED,
                "missing": setup_check.missing(s, root)}

    @app.get("/settings/{tab}", response_class=HTMLResponse)
    async def settings_page(request: Request, tab: str):
        if tab not in dict(TABS):
            return HTMLResponse("not found", status_code=404)
        conn, flash = conn_of(), state.flash
        state.flash = None
        try:
            try:
                data, problem = data_for(tab), None
            except (OSError, yaml.YAMLError, StrategyError, AttributeError,
                    edit.Refused) as e:
                data, problem = {}, f"This page cannot be read ({type(e).__name__}): {e}"
            return page(request, conn, "settings.html", "settings", title="Settings", tab=tab,
                        tabs=TABS, d=data, s=get_settings(), problem=problem, flash=flash,
                        statuses=[(k, verb) for _, k, verb in pitches.STATUSES],
                        undo=edit.last_set(root), run=state.run, refresh=state.refresh)
        finally:
            conn.close()

    # ------------------------------------------------------------ first-run setup
    def gmail_ctx() -> dict:
        s = get_settings()
        return {"client": s.gmail_credentials_file.exists(), "sends": s.gmail_token_file.exists(),
                "reads": s.gmail_read_token_file.exists(),
                "busy": state.login is not None and state.login.poll() is None}
    state.login = None

    @app.get("/setup", response_class=HTMLResponse)
    async def setup(request: Request):
        conn, flash, s = conn_of(), state.flash, get_settings()
        state.flash = None
        gone = setup_check.missing(s, root)
        try:
            return page(request, conn, "setup.html", "setup", title="Setup", gone=gone,
                        steps=setup_check.STEPS, s=s, flash=flash, g=gmail_ctx(),
                        zone_note=autosend.zone_note(s, clock()),
                        files=paths.profile.exists() and edit.path_of(root, "env").exists())
        finally:
            conn.close()

    @app.post("/setup/files")
    async def setup_files(request: Request):
        made = setup_wizard.create_files(root)
        state.flash = {"lines": ["Made: " + ", ".join(made) if made else "All files are there."]}
        return Response(status_code=200, headers={"HX-Redirect": "/setup"})

    @app.get("/setup/gmail")
    async def gmail_panel(request: Request):
        return templates.TemplateResponse(request, "_gmail.html", {"g": gmail_ctx()})

    @app.post("/setup/client")
    async def client_file(request: Request):
        up = (await request.form(max_files=1, max_fields=2)).get("file")
        if up is None or isinstance(up, str):
            return msg(request, "Choose the JSON file first.", True)
        try:
            setup_wizard.save_client(await up.read(100_000), get_settings().gmail_credentials_file)
        except setup_wizard.Refused as e:
            return msg(request, str(e), True)
        return Response(status_code=200, headers={"HX-Redirect": "/setup"})

    @app.post("/setup/login/{kind}")
    async def login(request: Request, kind: str):
        if kind not in setup_wizard.LOGINS:
            return HTMLResponse("not found", status_code=404)
        if not gmail_ctx()["busy"]:
            state.login = setup_wizard.start_login(kind, root, popen)
        return await gmail_panel(request)

    @app.post("/setup/strategy")
    async def first_fields(request: Request):
        """Shows what the AI suggests. Only "Save these fields" saves it."""
        def ask():
            s, conn = get_settings(), conn_of()
            try:
                return edit.suggest_fields(root, ai_factory(s, conn),
                                           llm.Budget(s.max_tokens_per_run), s.strategy_model)
            except db.Stop as e:                # no key for the provider
                raise edit.Refused(f"the AI cannot start: {e}") from None
            finally:
                conn.close()
        try:
            state.fields = await run_in_threadpool(ask)
        except edit.Refused as e:
            return msg(request, f"Not saved. {e}", True)
        return templates.TemplateResponse(request, "_fields.html", {
            "fields": yaml.safe_load(state.fields["strategy"])["fields"]})

    @app.post("/setup/strategy/save")
    async def save_first_fields(request: Request):
        def build(form):
            if edit.text_of(root, "strategy").strip() or not getattr(state, "fields", None):
                raise edit.Refused("there is no suggestion to save: press Suggest my fields again")
            return state.fields
        return await save(request, "setup", build, "your first target fields")

    @app.post("/setup/link")
    async def first_link(request: Request):
        return await save(request, "setup", lambda f: edit.edit_all_links(root, f, check_link),
                          "the resume link of every field")

    # ------------------------------------------------------------ saves
    @app.post("/settings/profile")
    async def save_basics(request: Request):
        return await save(request, "profile", lambda f: edit.edit_basics(root, f), "your profile")

    @app.post("/settings/item/{section}")
    async def save_item(request: Request, section: str):
        if section not in edit.ITEMS:
            return HTMLResponse("not found", status_code=404)
        return await save(request, "projects", lambda f: edit.edit_item(root, section, f),
                          "a project" if section == "projects" else "a job")

    @app.post("/settings/item/{section}/remove")
    async def drop_item(request: Request, section: str):
        if section not in edit.ITEMS:
            return HTMLResponse("not found", status_code=404)
        return await save(request, "projects", lambda f: edit.remove_item(root, section, f),
                          "one item removed")

    @app.post("/settings/pitch/check")
    async def check_pitch(request: Request):
        f = await request.form()
        why = edit.pitch_state(root, str(f.get("item", "")), str(f.get("text", "")))
        return msg(request, why or "This pitch fits its status and your profile.", bool(why))

    @app.post("/settings/pitch")
    async def save_pitch(request: Request):
        return await save(request, "pitches", lambda f: edit.edit_pitch(root, f), "a pitch")

    @app.post("/settings/about")
    async def save_about(request: Request):
        return await save(request, "pitches", lambda f: edit.edit_about(root, f),
                          "the about-me line and questions")

    @app.post("/settings/field")
    async def save_field(request: Request):
        return await save(request, "targets", lambda f: edit.edit_field(root, f, check_link),
                          "a target field")

    @app.post("/settings/field/remove")
    async def drop_field(request: Request):
        return await save(request, "targets", lambda f: edit.remove_field(root, f),
                          "a target field removed")

    @app.post("/settings/cities")
    async def save_cities(request: Request):
        return await save(request, "targets", lambda f: edit.edit_env(root, f, edit.TARGETS),
                          "your cities")

    @app.post("/settings/sending")
    async def save_sending(request: Request):
        return await save(request, "sending", lambda f: edit.edit_env(root, f, edit.SENDING),
                          "the sending settings")

    @app.post("/settings/ai")
    async def save_ai(request: Request):
        def look():
            s = get_settings()
            used = {s.llm_provider, s.scout_provider, s.writer_provider, s.checker_provider}
            if "lmstudio" not in used:
                return []
            try:
                llm.LMStudioProvider(s.lmstudio_model).check()
            except db.Stop as e:
                return [str(e)]
            return []
        return await save(request, "ai", lambda f: edit.edit_env(root, f, edit.AI),
                          "the AI settings", look)

    @app.post("/settings/mode")
    async def save_mode(request: Request):
        return await save(request, "sending", lambda f: edit.edit_mode(
            root, f, setup_check.missing(get_settings(), root)), "the mode")

    @app.post("/settings/undo")
    async def undo(request: Request):
        def work():
            before = snapshot()
            what = edit.undo(root, paths.lock, clock())
            after(before, f"Undone: {what}. The old values are back.")
        try:
            await run_in_threadpool(work)
        except edit.Refused as e:
            return msg(request, str(e), True)
        log("settings_undo", path=get_settings().log_path)
        return Response(status_code=200, headers={"HX-Refresh": "true"})

    @app.post("/settings/refresh")
    async def refresh_now(request: Request):
        """The refresh of the resume page, but your own target fields stay as you wrote them."""
        why = start("refresh_keep")
        return msg(request, why or "Refresh started.", bool(why))
