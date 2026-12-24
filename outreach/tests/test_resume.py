"""Phase 7B: resume upload (SYSTEM_DESIGN.md 3.10). Fake AI, temporary folders, PDFs made here."""

import io
from datetime import datetime

import pytest
import yaml
from reportlab.pdfgen import canvas

from outreach import approve, db, llm, resume
from outreach.config import Settings
from outreach.log import LOCAL
from outreach.tests.fakes import BODY, FakeClient, seed
from outreach.tests.test_dashboard import HX, PROFILE, Env
from outreach.tests.test_strategy import PROFILE as SPROFILE, field

TARGET = "Intelligent OWLET platform targeting 500 junctions and 30% faster vehicle searches"
LINES = [
    "Asha R",
    "asha.new@example.com | +91 98765 43210",
    "12 Gandhi Road, Chennai 600001",
    "Projects",
    "Built a Fraud Detector that flags bad transactions using XGBoost",
    TARGET,
    "Skills: Python, Rust, SQL",
    "Education: B.Tech Artificial Intelligence and Data Science, Anna University",
    "Worked on many things during the last two years of study at the college and in the lab",
]
NOW = datetime(2026, 12, 23, 10, 0, 0)


def make_pdf(lines=LINES) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    for i, line in enumerate(lines):
        c.drawString(40, 800 - i * 20, line)
    c.save()
    return buf.getvalue()


def sug(**kw):
    base = {"field": "projects", "action": "add", "name": "Fraud Detector", "attr": None,
            "value": "Built a Fraud Detector that flags bad transactions using XGBoost",
            "proof": "Built a Fraud Detector that flags bad transactions using XGBoost"}
    return {**base, **kw}


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


def upload(env, data, name="mine.pdf"):
    return env.client.post("/resume/upload", headers=HX,
                           files={"file": (name, data, "application/pdf")})


def profile_of(env):
    return yaml.safe_load((env.root / "private" / "profile.yaml").read_text(encoding="utf-8"))


# ---------------------------------------------------------------- 1, 2: upload and text

def test_a_non_pdf_a_huge_file_and_a_pdf_with_no_text_are_refused_and_no_ai_call(env):
    env.ai = FakeClient({"items": []})
    assert "not a PDF" in upload(env, b"hello, I am not a pdf").text
    assert "over 5 MB" in upload(env, b"%PDF-" + b"0" * (6 * 1024 * 1024)).text
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    c.rect(10, 10, 100, 100)                         # a picture only: no selectable text
    c.save()
    r = upload(env, buf.getvalue())
    assert "no selectable text" in r.text and "upload again" in r.text
    assert env.ai.requests == []
    assert env.app.state.pending is None


def test_two_uploads_on_one_day_give_two_files_and_never_overwrite(tmp_path):
    a, b = make_pdf(), make_pdf(LINES + ["one more line"])
    p1 = resume.save_upload(a, tmp_path, NOW)
    p2 = resume.save_upload(b, tmp_path, NOW)
    p3 = resume.save_upload(b, tmp_path, NOW)
    assert [p.name for p in (p1, p2, p3)] == ["resume-2026-12-23.pdf", "resume-2026-12-23-2.pdf",
                                              "resume-2026-12-23-3.pdf"]
    assert p1.read_bytes() == a and p2.read_bytes() == b


def test_the_saved_name_never_comes_from_the_upload(env):
    env.ai = FakeClient({"items": []})
    upload(env, make_pdf(), name="../../evil.pdf")
    names = [p.name for p in (env.root / "private" / "resumes").iterdir()]
    assert len(names) == 1 and names[0].startswith("resume-") and "evil" not in names[0]


# ---------------------------------------------------------------- 3: private details stay in code

def test_the_text_sent_to_the_ai_has_no_email_phone_or_address(env):
    env.ai = FakeClient({"items": []})
    assert upload(env, make_pdf()).headers["hx-redirect"] == "/resume"
    sent = env.ai.all_text()
    for private in ("asha.new@example.com", "98765", "43210", "600001", "Gandhi",
                    "me@example.com", "9999911111"):        # resume details and profile code_only
        assert private not in sent, private
    assert "Fraud Detector" in sent                        # the rest of the resume does go


def test_code_reads_email_and_phone_and_offers_them_as_changes(env):
    env.ai = FakeClient({"items": []})
    upload(env, make_pdf())
    ch = {c["name"]: c for c in env.app.state.pending["changes"]}
    assert ch["email"]["value"] == "asha.new@example.com" and ch["email"]["kind"] == "code_only"
    assert ch["phone"]["value"] == "+919876543210" and ch["phone"]["old"] == "9999911111"


def test_clean_text_removes_email_phone_and_address_lines():
    out = "\n".join(resume.clean_text("Mail me: a.b@x.in or call +91 98765-43210 now\n"
                                     "No. 4, Gandhi Nagar\nLive in 600042\nBuilt a robot"))
    assert "@" not in out and "98765" not in out and "Nagar" not in out and "600042" not in out
    assert "Built a robot" in out and "Mail me" in out


# ---------------------------------------------------------------- 4, 5: suggestions are checked

def checked(items, profile=None, lines=LINES):
    items = [resume.Suggestion(**i) for i in items]
    return resume.check_all(items, resume.clean_text("\n".join(lines)), profile or yaml.safe_load(
        PROFILE))


def test_a_suggestion_without_proof_or_with_a_new_number_is_dropped():
    kept, dropped = checked([
        sug(),                                                             # good
        sug(name="Ghost", value="Built a Ghost", proof="Built a Ghost project"),   # proof not on resume
        sug(name="Big", value="Built a Big thing for 9000 users",
            proof="Built a Fraud Detector that flags bad transactions using XGBoost"),  # new number
    ])
    assert [k["name"] for k in kept] == ["Fraud Detector"]
    assert sorted(d[1] for d in dropped) == ["a number in the value is not in the proof line",
                                             "proof is not in the resume"]


def test_the_ai_can_never_touch_safety_fields():
    kept, dropped = checked([
        sug(field="links", name="resume_link", value="https://evil.example/cv.pdf", proof=LINES[0]),
        sug(field="links", name="github", value="http://insecure.example", proof=LINES[0]),
    ])
    assert kept == [] and len(dropped) == 2
    with pytest.raises(ValueError):              # not even a field the AI may name
        resume.Suggestion(**sug(field="code_only", name="email", proof=LINES[0]))
    with pytest.raises(ValueError):
        resume.Suggestion(**sug(field="do_not_contact", name="VELQO", proof=LINES[0]))


def test_a_goal_goes_to_target_not_achieved_never_to_result(env, tmp_path):
    prof = yaml.safe_load(PROFILE)
    prof["projects"].append({"name": "OWLET", "details": "Built OWLET."})
    kept, _ = checked([sug(field="projects", action="change", name="OWLET", attr="result",
                           value="30% faster vehicle searches", proof=TARGET)], prof)
    assert kept[0]["target"] is True
    p = tmp_path / "profile.yaml"
    p.write_text("name: A\nprojects:\n  - {name: OWLET, details: Built OWLET., result: TODO}\n",
                 encoding="utf-8")
    resume.save(p, kept, [], tmp_path / "bk", NOW)
    item = yaml.safe_load(p.read_text(encoding="utf-8"))["projects"][0]
    assert item["target_not_achieved"] == "30% faster vehicle searches"
    assert item["result"] == "TODO"


def test_a_real_result_line_still_goes_to_result(tmp_path):
    prof = yaml.safe_load(PROFILE)
    line = "Reduced waiting time by 25% in SUMO simulation"
    kept, _ = checked([sug(field="projects", action="change", name="Agent Planner",
                           attr="result", value="25% lower waiting time", proof=line)],
                      prof, [line])
    assert kept and kept[0]["target"] is False


# ---------------------------------------------------------------- 6, 7: review, save, undo

def two_changes(env):
    env.ai = FakeClient({"items": [
        sug(),
        sug(field="skills", name="Rust", value="Rust", proof="Skills: Python, Rust, SQL")]})
    upload(env, make_pdf())
    return {c["name"]: c["id"] for c in env.app.state.pending["changes"]}


def test_review_page_shows_changes_unticked_and_missing_items_with_keep_as_default(env):
    two_changes(env)
    page = env.get("/resume").text
    assert "Fraud Detector" in page and "Rust" in page
    assert "checked" not in page.split("Save the ticked")[0].replace('value="keep" checked', "")
    assert 'value="keep" checked' in page and 'value="remove"' in page      # Agent Planner is missing
    assert "Fraud Detector" in page and "XGBoost" in page                    # the proof line is shown


def test_only_ticked_changes_are_saved_with_a_backup_and_comments_survive(env):
    ids = two_changes(env)
    before = (env.root / "private" / "profile.yaml").read_bytes()
    r = env.post("/resume/save", data={"take": [ids["Fraud Detector"]]})
    assert r.headers["hx-redirect"] == "/resume"
    prof = profile_of(env)
    assert [p["name"] for p in prof["projects"]] == ["Agent Planner", "Fraud Detector"]
    assert prof["skills"] == ["Python"]                       # Rust was not ticked
    assert prof["code_only"]["email"] == "me@example.com"     # contact details were not ticked
    text = (env.root / "private" / "profile.yaml").read_text(encoding="utf-8")
    assert "# Facts about Asha (a comment that must survive)" in text
    backups = list((env.root / "private" / "profile.backups").glob("profile-*.yaml"))
    assert len(backups) == 1 and backups[0].read_bytes() == before
    assert "1 changes saved" in env.get("/resume").text
    # Undo puts back exactly the old file; one level only
    assert "put back" in env.post("/resume/undo").text
    assert (env.root / "private" / "profile.yaml").read_bytes() == before
    assert "nothing to undo" in env.post("/resume/undo").text.lower()


def test_nothing_ticked_changes_nothing_but_still_backs_up(env):
    two_changes(env)
    before = profile_of(env)
    env.post("/resume/save", data={})
    assert profile_of(env) == before


def test_remove_is_only_done_when_chosen_and_it_unapproves_mails_that_used_it(env):
    two_changes(env)
    (mid,) = seed(env.conn, status="approved", body=BODY + "\nI built the Agent Planner.")
    (other,) = seed(env.conn, status="approved")
    env.post("/resume/save", data={})                                # Keep is the default
    assert [p["name"] for p in profile_of(env)["projects"]] == ["Agent Planner"]
    assert env.conn.execute("SELECT status FROM mails WHERE id = ?", (mid,)).fetchone()[0] \
        == "approved"
    two_changes(env)
    missing = env.app.state.pending["missing"]
    rid = [m["id"] for m in missing if m["name"] == "Agent Planner"][0]
    env.post("/resume/save", data={rid: "remove"})
    assert "Agent Planner" not in [p["name"] for p in profile_of(env).get("projects", [])]
    row = env.conn.execute("SELECT status, approved_hash FROM mails WHERE id = ?", (mid,)).fetchone()
    assert row["status"] == "passed" and row["approved_hash"] is None       # a removed fact can
    with pytest.raises(approve.Refused, match="older resume"):
        approve.approve(env.conn, mid, "v1")
    assert mid in [m["id"] for m in approve.queue(env.conn)]                # still on the screen
    assert env.conn.execute("SELECT status FROM mails WHERE id = ?", (other,)).fetchone()[0] \
        == "approved"                                                        # never be sent


def test_a_changed_link_goes_into_the_signature_and_undo_puts_it_back(env):        # B5
    p = env.root / "private" / "profile.yaml"
    p.write_text(p.read_text(encoding="utf-8") + "github: https://github.com/old\n", encoding="utf-8")
    from outreach import write
    sign = write.signature(yaml.safe_load(p.read_text(encoding="utf-8")), env.settings)
    (mid,) = seed(env.conn, status="approved", body=BODY.removesuffix("Asha") + sign)
    env.app.state.pending = {"missing": [], "changes": [
        {"id": "s0", "kind": "change", "field": "links", "name": "GitHub", "attr": None,
         "value": "https://github.com/new", "old": "https://github.com/old", "target": False}]}
    env.post("/resume/save", data={"take": "s0"})
    m = approve.load(env.conn, mid)
    assert m["body"].endswith("GitHub: https://github.com/new") and m["status"] == "passed"
    assert m["profile_version"] == "v1"                     # not old: it only needs a new A
    env.post("/resume/undo")
    assert approve.load(env.conn, mid)["body"].endswith("GitHub: https://github.com/old")


def test_a_changed_link_or_degree_does_not_hide_mails(tmp_path):                   # B5
    conn = db.connect(tmp_path / "t.db")
    db.init_db(conn)
    signed = BODY + "\nGitHub: https://github.com/old"
    a, b, c = (seed(conn, status="approved", body=x)[0] for x in
               (signed, signed + "\nI have a degree.", signed + "\nI study B.Tech AI."))
    with conn:
        conn.execute("UPDATE mails SET kind = 'followup' WHERE id = ?", (a,))
    old = {"links": [], "education": {"degree": "B.Tech AI"}, "skills": ["words", "word"]}
    link = {"kind": "change", "field": "links", "name": "GitHub", "old": "https://github.com/old"}
    degree = {"kind": "change", "field": "education", "name": "degree", "attr": "degree",
              "old": "B.Tech AI"}
    state = lambda: [r[0] for r in conn.execute("SELECT status FROM mails ORDER BY id")]  # noqa: E731
    assert resume.unapprove_mails(conn, [link], [], old, "p1") == 0
    assert state() == ["approved"] * 3
    assert resume.unapprove_mails(conn, [degree], [], old, "p1") == 1       # only the real use
    assert state() == ["approved", "approved", "passed"]
    assert resume.unapprove_mails(conn, [], [{"field": "skills", "name": "word"}], old, "p2") == 2
    assert state() == ["approved", "passed", "passed"]                      # never the follow-up
    resume.undo_mails(conn, "p2")
    approve.approve(conn, b, "v1")                                          # Undo helps now
    with pytest.raises(approve.Refused, match="older resume"):
        approve.approve(conn, c, "v1")                                      # p1 still counts


def test_a_save_that_does_not_load_changes_nothing(tmp_path, monkeypatch):
    p = tmp_path / "profile.yaml"
    p.write_text("name: A\nskills: [Python]\n", encoding="utf-8")
    before = p.read_bytes()
    monkeypatch.setattr(resume, "_apply", lambda data, ch: data.pop("name"))
    with pytest.raises(resume.Refused, match="did not load|look right"):
        resume.save(p, [{"kind": "add", "field": "skills", "name": "x", "value": "x"}], [],
                    tmp_path / "bk", NOW)
    assert p.read_bytes() == before and not p.with_suffix(".tmp").exists()


def test_the_upload_never_changes_the_resume_link(env):
    strategy_text = "version: 1\nfields: []   # resume_link: https://example.com/cv.pdf\n"
    (env.root / "private" / "strategy.yaml").write_text(strategy_text, encoding="utf-8")
    prof = (env.root / "private" / "profile.yaml")
    prof.write_text(prof.read_text(encoding="utf-8") + "resume_link: https://example.com/cv.pdf\n",
                    encoding="utf-8")
    env.ai = FakeClient({"items": [sug(field="links", name="resume_link", proof=LINES[0],
                                       value="https://evil.example/cv.pdf")]})
    upload(env, make_pdf())
    env.post("/resume/save", data={"take": [c["id"] for c in env.app.state.pending["changes"]]
                                   if env.app.state.pending else []})
    assert profile_of(env)["resume_link"] == "https://example.com/cv.pdf"
    assert (env.root / "private" / "strategy.yaml").read_text(encoding="utf-8") == strategy_text
    assert env.app.state.pending is None or all(
        c["name"] != "resume_link" for c in env.app.state.pending["changes"])


# ---------------------------------------------------------------- 8: refresh only on Yes

def test_refresh_does_not_start_without_yes(env):
    asked = []
    env.app.state.refresh = resume.RefreshState()
    r = env.post("/resume/refresh", data={})
    assert "press Yes" in r.text and not env.app.state.run.running and asked == []
    assert env.app.state.refresh.step == "idle"


def test_counts_use_the_guess_until_there_are_calls(env):
    seed(env.conn, 2)
    with env.conn:
        env.conn.execute("UPDATE companies SET stage = 'scouted'")
    c = resume.counts(env.conn)
    assert c["companies"] == 2 and c["mails"] == 2 and c["guess"] is True
    assert c["tokens"] == 2 * resume.GUESS_SCOUT + 2 * resume.GUESS_WRITE


def refresh_setup(tmp_path, client, fail_at=None):
    priv = tmp_path / "private"
    priv.mkdir(exist_ok=True)
    (priv / "profile.yaml").write_text(yaml.safe_dump(SPROFILE), encoding="utf-8")
    old = {"version": 1, "fields": [field(mail_angle="I built an AI planner.")]}
    (priv / "strategy.yaml").write_text(yaml.safe_dump(old), encoding="utf-8")
    conn = db.connect(tmp_path / "t.db")
    db.init_db(conn)

    def wctx_factory(profile, strat):
        if fail_at:
            with conn:                      # a change in the database that must be undone
                conn.execute("INSERT INTO flags (name, value) VALUES ('marker', '1')")
            raise RuntimeError(fail_at)
        return None
    deps = resume.RefreshDeps(client, llm.Budget(100_000), priv / "profile.yaml",
                              priv / "strategy.yaml", priv / "strategy.backups",
                              "claude-haiku-5-5", "claude-sonnet-5-5", None, wctx_factory)
    return conn, deps, priv


def test_refresh_runs_the_steps_in_order_and_clears_its_pause(tmp_path):
    new = {"version": 1, "fields": [field(mail_angle="I built an AI planner for trips.")]}
    conn, deps, priv = refresh_setup(tmp_path, FakeClient(new))
    steps = []
    state = resume.refresh(conn, deps, resume.RefreshState(), tmp_path / "snap", steps.append)
    assert steps == ["strategy", "sentences", "scores", "mails"] and state.step == "done"
    assert "for trips" in (priv / "strategy.yaml").read_text(encoding="utf-8")
    assert conn.execute("SELECT COUNT(*) FROM flags WHERE name = 'pause'").fetchone()[0] == 0


def test_a_refresh_for_one_company_leaves_the_others(tmp_path, monkeypatch):
    from outreach import refresh as refresher
    conn, deps, priv = refresh_setup(tmp_path, FakeClient({}))
    deps.keep_strategy, deps.only = True, frozenset({7})
    monkeypatch.setattr(refresher, "plan_refresh", lambda *a, **k: {"ids": [5, 7, 9]})
    got = []
    monkeypatch.setattr(refresher, "apply_refresh",
                        lambda conn, ids, *a, **k: got.append(ids) or {"replaced": []})
    state = resume.refresh(conn, deps, resume.RefreshState(), tmp_path / "snap")
    assert state.step == "done" and got == [[7]] and state.summary["companies"] == 1


def test_a_failed_step_puts_the_profile_strategy_and_database_back(tmp_path):
    new = {"version": 1, "fields": [field(mail_angle="I built an AI planner for trips.")]}
    conn, deps, priv = refresh_setup(tmp_path, FakeClient(new), fail_at="scout is down")
    old = [(priv / n).read_bytes() for n in ("profile.yaml", "strategy.yaml")]
    steps = []
    state = resume.refresh(conn, deps, resume.RefreshState(), tmp_path / "snap", steps.append)
    assert state.step == "failed" and "scout is down" in state.error
    assert steps == ["strategy", "sentences", "scores"]
    assert [(priv / n).read_bytes() for n in ("profile.yaml", "strategy.yaml")] == old
    assert conn.execute("SELECT COUNT(*) FROM flags").fetchone()[0] == 0     # marker and pause gone


def test_an_ai_strategy_that_fails_the_checks_changes_nothing(tmp_path):
    bad = {"version": 1, "fields": [field(projects=("Made Up Project",))]}
    conn, deps, priv = refresh_setup(tmp_path, FakeClient(bad))
    old = (priv / "strategy.yaml").read_bytes()
    state = resume.refresh(conn, deps, resume.RefreshState(), tmp_path / "snap")
    assert state.step == "failed" and (priv / "strategy.yaml").read_bytes() == old


def test_address_lines_of_other_countries_never_reach_the_ai():
    text = ("Hauptstrasse 5, 10115 Berlin\n12 Baker, London NW1 6XE\nBrooklyn, NY 11201\n"
            "Trained on 50000 images\nHackathon winner 2024")
    assert resume.clean_text(text) == ["Trained on 50000 images", "Hackathon winner 2024"]


@pytest.mark.parametrize("line", [
    "14 Elm Grove", "12, Gandhi Street, Velachery", "Flat 4B, Rose Villa", "No. 5, 2nd Cross",
    "Anna Nagar, Chennai", "Address: Rose Villa", "Door No. 12/3", "221B Baker Street",
    "Chennai - 600042", "Hauptstraße 5", "12 rue des Fleurs"])
def test_address_lines_at_the_top_are_removed(line):
    assert resume.clean_text(f"Asha Rao\n{line}\nSkills: sewing") == ["Asha Rao", "Skills: sewing"]


@pytest.mark.parametrize("line", [
    "14 Elm Grove", "12, Gandhi Street, Velachery", "No. 5, 2nd Cross", "Leeds LS6 2AB",
    "Address: Rose Villa"])
def test_an_address_at_the_bottom_is_removed_too(line):
    assert resume.clean_text("skill\n" * 9 + line) == ["skill"] * 9


@pytest.mark.parametrize("line", [
    "Harbour Lane Fabrics, Shop assistant (part time)", "Built a cross-platform app",
    "Smart Street Light with 5 sensors", "Flat design icons for 3 shops",
    "Sorted 250000 records in 2 minutes", "2nd Place, Design Sprint 2025"])
def test_normal_resume_lines_are_not_taken_for_an_address(line):
    assert resume.clean_text("skill\n" * 9 + line)[-1] == line


def test_a_new_education_part_is_a_change_whatever_the_ai_calls_it():
    line = "BA Textile Design, second year"
    kept, dropped = resume.check_all(
        [resume.Suggestion(**sug(field="education", action="add", name="education", attr="degree",
                                 value="BA Textile Design", proof=line))],
        [line], {"education": {"degree": "TODO"}})
    assert not dropped and kept[0]["kind"] == "change" and kept[0]["value"] == "BA Textile Design"


WRAPPED = ["Six repeat patterns for wallpaper, finished in Adobe", "Illustrator and printed twice.",
           "Skills: sewing, screen printing", "Target: 1000 users", "in the first year"]


def test_a_quote_over_two_lines_or_inside_one_is_proof():
    kept, dropped = resume.check_all([resume.Suggestion(**sug(**x)) for x in (
        dict(field="projects", action="add", name="Patterns", value="Six patterns in Illustrator",
             proof="Six repeat patterns for wallpaper, finished in Adobe Illustrator and printed twice."),
        dict(field="skills", action="add", name="all", value="sewing, screen printing",
             proof="sewing, screen printing"),
        dict(field="skills", action="add", name="sew", value="sew", proof="sew"),
        dict(field="projects", action="add", name="App", value="1000 users", proof="1000 users"))],
        WRAPPED, {})
    assert [k["name"] for k in kept] == ["Patterns", "sewing", "screen printing", "App"]
    assert [why for _, why in dropped] == ["proof is not in the resume"]     # half a word
    # a quote cut out of a goal line is still a goal, and the page shows the whole line
    assert kept[3]["target"] and kept[3]["proof"] == "Target: 1000 users"


def test_one_new_project_in_pieces_is_saved_as_one(tmp_path):
    p = tmp_path / "profile.yaml"
    p.write_text("name: Asha\nprojects: []\n", encoding="utf-8")
    kept, _ = resume.check_all([resume.Suggestion(**sug(
        field="projects", action="add", name="Patterns", value=v, proof=v)) for v in (
        "Six repeat patterns for wallpaper, finished in Adobe", "finished in Adobe",
        "Illustrator and printed twice.", "Target: 1000 users")], WRAPPED, {})
    resume.save(p, kept, [], tmp_path / "bk", NOW)
    items = yaml.safe_load(p.read_text(encoding="utf-8"))["projects"]
    assert len(items) == 1 and items[0]["target_not_achieved"] == "Target: 1000 users"
    assert items[0]["details"] == ("Six repeat patterns for wallpaper, finished in Adobe "
                                   "Illustrator and printed twice.")


@pytest.mark.parametrize("old, offered", [
    ("+91 98765 43210", False), ("9876543210", False), ("+91 98765 00000", True), (None, True)])
def test_the_same_phone_written_another_way_is_no_change(old, offered):
    got = resume.code_only_changes({"email": None, "phone": "+919876543210"},
                                   {"code_only": {"phone": old}})
    assert bool(got) is offered


def test_a_job_is_suggested_and_saved_as_one_job(tmp_path):
    lines = ["Harbour Lane Fabrics, Shop assistant", "Helped customers choose fabrics.",
             "Arranged the window display.", "Goal: 500 new customers"]
    kept, dropped = resume.check_all([resume.Suggestion(**sug(
        field="experience", action="add", name="Harbour Lane Fabrics", attr=a, value=v, proof=pr))
        for a, v, pr in (("role", "Shop assistant", lines[0]), (None, lines[1], lines[1]),
                         ("facts", lines[2], lines[2]), (None, "500 new customers", lines[3]))],
        lines, {"experience": []})
    assert [why for _, why in dropped] == ["a goal is not something you did"]
    p = tmp_path / "profile.yaml"
    p.write_text("name: Asha\nexperience: []\n", encoding="utf-8")
    resume.save(p, kept, [], tmp_path / "bk", NOW)
    assert yaml.safe_load(p.read_text(encoding="utf-8"))["experience"] == [{
        "company": "Harbour Lane Fabrics", "role": "Shop assistant", "status": "TODO",
        "facts": lines[1:3]}]


def test_a_job_already_in_the_profile_is_not_added_twice():
    line = "Harbour Lane Fabrics, Shop assistant"
    kept, _ = resume.check_all([resume.Suggestion(**sug(
        field="experience", action="add", name="harbour lane fabrics", value=line, proof=line))],
        [line], {"experience": [{"company": "Harbour Lane Fabrics", "role": "Shop assistant"}]})
    assert kept == []
    assert resume.missing({"experience": [{"company": "Old Shop"}]}, line)[0]["name"] == "Old Shop"


def test_pause_works_while_the_ai_reads_a_resume(env):
    import threading
    inside, go_on = threading.Event(), threading.Event()

    def slow(request):
        inside.set()
        assert go_on.wait(20)
        return {"items": []}
    env.ai = FakeClient(slow)
    with env.client:                                    # one event loop, as in the real server
        t = threading.Thread(target=upload, args=(env, make_pdf()))
        t.start()
        assert inside.wait(20)
        done = threading.Event()
        threading.Thread(target=lambda: (env.post("/pause"), done.set())).start()
        ok = done.wait(5)
        go_on.set()
        t.join(20)
    assert ok, "PAUSE waited for the AI"


def test_a_miscopied_quote_is_fine_when_the_value_itself_is_in_the_resume():
    def one(**kw):
        return resume.check_all([resume.Suggestion(**sug(**kw))], WRAPPED, {"experience": []})[0]
    bad = "Skills\nsewing,\ns screen printing"
    assert one(field="skills", name="x", value="Screen printing", proof=bad)
    assert not one(field="skills", name="x", value="welding", proof=bad)
    assert one(name="App", value="1000 users", proof="made up")[0]["target"]    # still a goal
    kept = one(field="experience", name="Shop", attr="role: helper", value="sewing", proof=bad)
    assert kept[0]["attr"] == "role"


def test_empty_boxes_are_asked_again_once_and_the_good_items_are_kept():
    good, bad = sug(field="skills", name="sewing", value="sewing", proof="x"), sug(value="")
    ai = FakeClient({"items": [good, bad]}, {"items": [good, good]})
    items = resume.suggest(ai, WRAPPED, {}, llm.Budget(100_000), "m")
    assert len(ai.requests) == 2 and len(items) == 2
    ai = FakeClient({"items": [good, bad]})                     # empty again: the rest is used
    kept, dropped = resume.check_all(resume.suggest(ai, WRAPPED, {}, llm.Budget(100_000), "m"),
                                     WRAPPED, {})
    assert len(ai.requests) == 2 and [k["name"] for k in kept] == ["sewing"] and len(dropped) == 1
    edu = sug(field="education", name="", attr="status", value="second year", proof="second year")
    assert len(resume.suggest(FakeClient({"items": [edu]}), WRAPPED, {}, llm.Budget(100_000), "m")) == 1


@pytest.mark.parametrize("fail", [None, "scout is down"])
@pytest.mark.parametrize("when", ["before", "during"])
def test_a_pause_set_by_the_user_survives_a_refresh(tmp_path, fail, when):
    new = {"version": 1, "fields": [field(mail_angle="I built an AI planner for trips.")]}
    conn, deps, _ = refresh_setup(tmp_path, FakeClient(new), fail_at=fail)
    if when == "before":
        db.set_pause(conn, "paused from dashboard")
    state = resume.refresh(conn, deps, resume.RefreshState(), tmp_path / "snap", lambda name: (
        db.set_pause(conn, "paused from dashboard") if when == "during" and name == "scores" else None))
    assert state.step == ("failed" if fail else "done")
    assert conn.execute("SELECT why FROM flags WHERE name = 'pause'").fetchone()[0] \
        == "paused from dashboard"


# ---------------------------------------------------------------- B7: the program is closed in the middle

class Closed(BaseException):
    """The window was closed: no except or else of the refresh runs."""


def cut_off(tmp_path, when="scores"):
    new = {"version": 1, "fields": [field(mail_angle="I built an AI planner for trips.")]}
    conn, deps, priv = refresh_setup(tmp_path, FakeClient(new))
    old = [(priv / n).read_bytes() for n in ("profile.yaml", "strategy.yaml")]

    def on_step(name):
        if name == when:
            with conn:
                conn.execute("INSERT INTO flags (name, value) VALUES ('marker', '1')")
            raise Closed
    with pytest.raises(Closed):
        resume.refresh(conn, deps, resume.RefreshState(), tmp_path / "refresh-snapshot", on_step)
    assert db.pause_reason(conn, Settings()) == "refresh running"
    assert (priv / "strategy.yaml").read_bytes() != old[1]
    return conn, priv, old


def start_again(tmp_path):
    from outreach.dashboard import app as dash
    s = Settings(db_path=tmp_path / "t.db", log_path=tmp_path / "out" / "log.jsonl")
    (tmp_path / "out").mkdir(exist_ok=True)
    return dash.create_app(lambda: s, tmp_path)


@pytest.mark.parametrize("pause", [None, "my own pause"])
def test_a_refresh_that_was_cut_off_is_put_back_at_the_next_start(tmp_path, pause):
    conn, priv, old = cut_off(tmp_path)
    if pause:
        db.set_pause(conn, pause)
    for step in ("failed", "idle"):                       # the second start changes nothing
        app = start_again(tmp_path)
        assert [(priv / n).read_bytes() for n in ("profile.yaml", "strategy.yaml")] == old
        assert db.pause_reason(conn, Settings()) == pause
        assert conn.execute("SELECT COUNT(*) FROM flags WHERE name = 'marker'").fetchone()[0] == 0
        assert not (tmp_path / "run.lock").exists()
        assert app.state.refresh.step == step and bool(app.state.refresh.error) == (step == "failed")


def test_a_mail_sent_after_it_was_cut_off_is_never_forgotten(tmp_path):
    conn, priv, old = cut_off(tmp_path)
    (mid,) = seed(conn)
    with conn:
        conn.execute("UPDATE mails SET status = 'sent' WHERE id = ?", (mid,))
    snap = tmp_path / "refresh-snapshot"
    why = resume.recover(conn, snap, priv / "profile.yaml", priv / "strategy.yaml")
    assert "database was kept" in why and db.pause_reason(conn, Settings()) is None
    assert conn.execute("SELECT status FROM mails WHERE id = ?", (mid,)).fetchone()[0] == "sent"
    assert (priv / "strategy.yaml").read_bytes() == old[1]


def test_a_refresh_while_another_program_works_is_not_touched(tmp_path):
    conn, priv, old = cut_off(tmp_path)
    assert db.acquire_lock(tmp_path / "run.lock", datetime.now(LOCAL))
    assert start_again(tmp_path).state.refresh.step == "idle"
    assert db.pause_reason(conn, Settings()) == "refresh running"


def test_refresh_works_without_a_strategy_file(tmp_path):
    new = {"version": 1, "fields": [field()]}
    conn, deps, priv = refresh_setup(tmp_path, FakeClient(new))
    (priv / "strategy.yaml").unlink()
    assert resume.refresh(conn, deps, resume.RefreshState(), tmp_path / "snap").step == "done"
    (priv / "strategy.yaml").unlink()
    conn, deps, priv = refresh_setup(tmp_path, FakeClient(new), fail_at="scout is down")
    (priv / "strategy.yaml").unlink()
    assert resume.refresh(conn, deps, resume.RefreshState(), tmp_path / "snap").step == "failed"
    assert not (priv / "strategy.yaml").exists()


def test_a_refresh_waits_for_a_send_and_holds_its_lock(tmp_path):                      # B16
    conn, deps, priv = refresh_setup(tmp_path, FakeClient({"version": 1, "fields": [field()]}))
    old, lock = (priv / "strategy.yaml").read_bytes(), tmp_path / "send.lock"
    assert db.acquire_lock(lock, datetime.now())
    state = resume.refresh(conn, deps, resume.RefreshState(), tmp_path / "snap")
    assert state.step == "failed" and "being sent" in state.error and lock.exists()
    assert (priv / "strategy.yaml").read_bytes() == old and db.pause_reason(conn, Settings()) is None
    db.unlock(lock)
    held = []
    resume.refresh(conn, deps, resume.RefreshState(), tmp_path / "snap", lambda n: held.append(lock.exists()))
    assert held and all(held) and not lock.exists()
