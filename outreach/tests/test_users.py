"""Phase 4 of docs/GENERALIZE.md: 8 invented users, each from an empty folder to the follow-up,
and 4 users with bad input. Fake AI, websites, DNS and Gmail (users.py); nothing real is sent."""

import hashlib
import html
import re
from datetime import timedelta

import pytest

from outreach import inbox, privacy, resume
from outreach.config import ROOT
from outreach.strategy import StrategyError
from outreach.tests.test_dashboard import HX
from outreach.tests.test_resume import make_pdf
from outreach.tests.users import FOLDER, GOOD, MONDAY, Person

OPT_OUT = "If this isn't for you, reply no and I won't write again."
FIRST = {"Dr. Anil Joshi": "Anil", "S. Ramesh": "Ramesh", "K. Selvam": "Selvam", "A. P. Kumar": "Kumar"}
# The author's name, projects and handle as hashes: the words themselves may not be in the code.
AUTHOR = {"c7e83b2768c906f8", "cb131bc1afee0115", "044ac2b48c52fa1e",
          "fa929a79ed2d58f5", "766d9e2ae8609e7d"}


def author_words(text: str) -> list[str]:
    words = re.findall(r"\w+", text.lower())
    return [w for w in words + [f"{a} {b}" for a, b in zip(words, words[1:])]
            if hashlib.sha256(w.encode()).hexdigest()[:16] in AUTHOR]


@pytest.fixture
def person(request, tmp_path, monkeypatch):
    p = Person(request.param, tmp_path, monkeypatch)
    yield p
    p.conn.close()


def expected_mail(p: Person, m: dict) -> str:
    """The whole mail, built here from the fixture files only."""
    c = p.company(m["company"])
    who = FIRST.get(c["person"]) or c["person"].split(" ")[0] or f"{c['name']} team"
    pitch = p.pitches["pitches"][p._field_of(c["description"])["best_projects"][0]]
    phone = p.profile["code_only"].get("phone", "TODO")
    links = [f"{label}: {p.profile[k]}" for label, k in (
        ("LinkedIn", "linkedin"), ("GitHub", "github"), ("Portfolio", "portfolio"))
             if p.profile.get(k, "TODO") != "TODO"][:2]
    sign = "\n".join([p.profile["name"], *([phone] if phone != "TODO" else []), *links])
    opener, hard = m["body"].split("\n\n")[1:3]
    assert opener == f"I read that {c['name']} works on {c['product']}." and c["product"] in hard.lower()
    question = next(q for q in p.pitches["questions"] if q in m["body"])
    link = p.strategy["fields"][0]["resume_link"]
    return "\n\n".join([f"Hi {who},", opener, hard, pitch, p.pitches["about_me"], question,
                        f"My resume: {link}", OPT_OUT, sign])


@pytest.mark.parametrize("person", GOOD, indirect=True)
def test_from_setup_to_the_follow_up(person):
    p = person
    p.set_up()
    assert p.missing() == {}

    p.pipeline()
    got = {r["name"]: (r["stage"], r["reason"]) for r in p.conn.execute("SELECT * FROM companies")}
    *good, last = [c["name"] for c in p.rows]
    assert {n: got[n] for n in good} == {n: ("written", None) for n in good}
    assert got[last][0] == "dropped" and re.match("outside region|do not contact", got[last][1])

    mails = p.mails()
    assert [m["company"] for m in mails] == good
    for m in mails:
        assert m["body"] == expected_mail(p, m) and (m["status"], m["warnings"]) == ("passed", None)
        assert m["email"] == p.company(m["company"])["email"]
        assert len(re.findall(r"https?://", m["body"])) <= 3 and "TODO" not in m["body"]
        assert author_words(m["subject"] + " " + m["body"]) == []
    seen_by_ai = p.ai.text() + p.fields_ai.all_text()
    private = [*p.profile["code_only"].values(), p.profile["education"]["college"], p.profile["name"]]
    assert [v for v in private if v != "TODO" and v in seen_by_ai] == []

    assert p.approve("y", "y", "n", "not now") == {"approved": 2, "rejected": 1, "edited": 0, "skipped": 0}
    rep = p.send(MONDAY)                                            # MODE=dry-run
    assert (rep.sent, p.gmail.calls, len(rep.outbox)) == ([], 0, 2)
    for path, m in zip(rep.outbox, mails):
        text = path.read_text(encoding="utf-8")
        assert m["body"] in text and "was NOT sent" in text and "would be skipped" not in text

    p.mode = "review"                                               # the fake Gmail from here
    rep = p.send(MONDAY)
    assert rep.stopped is None and p.gmail.sent == [m["email"] for m in mails[:2]]
    answered, silent = good[:2]
    assert inbox.run(p.conn, p.inbox(answered))["replies"] == [answered]

    p.paused = "true"
    friday = MONDAY + timedelta(days=4)                             # the 4th working day
    (fid,) = p.follow_ups(friday)                                   # none for the one who answered
    (f,) = p.mails("followup")
    assert f["company"] == silent and f["body"].startswith(mails[1]["body"].split("\n")[0])
    assert p.profile["name"] in f["body"] and author_words(f["body"]) == []
    assert p.approve("y")["approved"] == 1
    assert p.send(friday, p.inbox(answered)).sent == [] and p.gmail.calls == 2
    p.paused = "false"
    monday = MONDAY + timedelta(days=7)
    assert p.send(monday, p.inbox(answered)).sent == [fid] and p.gmail.last["thread_id"] == "t2"
    assert p.send(monday + timedelta(days=1), p.inbox(answered)).sent == []     # never a second time
    assert p.follow_ups(monday + timedelta(days=30)) == [] and p.gmail.calls == 3


# ---------------------------------------------------------------- the dashboard, for 2 users

@pytest.mark.parametrize("person, other", [("2_web_pune", "6_design_bengaluru"),
                                           ("6_design_bengaluru", "2_web_pune")], indirect=["person"])
def test_the_pages_show_this_user_and_nobody_else(person, other):
    from outreach.tests.users import load
    p, them = person, load(other, "profile.yaml")
    assert "Make my files" in p.web.get("/setup").text                      # an empty folder
    p.set_up()
    p.pipeline()
    urls = ["/", "/setup", "/review", "/companies", "/profile", "/results", "/resume",
            *(f"/settings/{t}" for t in ("profile", "projects", "pitches", "targets", "sending", "ai"))]
    pages = {u: p.web.get(u) for u in urls}
    assert {r.status_code for r in pages.values()} == {200}
    whole = html.unescape(" ".join(r.text for r in pages.values()))
    assert author_words(whole) == [] and "INVENTEDINVENTED" not in whole    # the key is only "set"
    not_ours = [them["name"], *(x["name"] for x in them["projects"]), them["code_only"]["email"]]
    assert [w for w in not_ours if w in whole] == []
    assert "Everything is ready" in pages["/setup"].text
    for x in p.profile["projects"]:
        assert x["name"] in pages["/settings/projects"].text
    first = p.mails()[0]
    assert all(line in html.unescape(pages["/review"].text) for line in first["body"].split("\n") if line)
    if "github" not in p.profile:
        assert "GitHub:" not in pages["/review"].text and "Portfolio: " in pages["/review"].text

    # Settings: a refused save says why, changes nothing and does not reload the form
    before = files_of(p), (p.root / ".env").read_bytes()
    for url, form, why in (
            ("/settings/sending", {"DAILY_NEW_LIMIT": "100"}, "25"),
            ("/settings/sending", {"MODE": "auto"}, "cannot be changed here"),
            ("/settings/cities", {"REGION": ""}, "city"),
            ("/settings/pitch", {"item": p.profile["projects"][0]["name"],
                                 "text": "I sold this to 900 shops."}, "")):
        tab = {"cities": "targets", "pitch": "pitches"}.get(url.split("/")[-1], "sending")
        r = p.web.post(url, headers=HX, data={"base": p.base(f"/settings/{tab}"), **form})
        assert "Not saved" in r.text and why in r.text, r.text
        assert not {"hx-redirect", "hx-refresh"} & set(r.headers)
    assert (files_of(p), (p.root / ".env").read_bytes()) == before

    # a good save, then Undo
    p.post("/settings/sending", base=p.base("/settings/sending"), DAILY_NEW_LIMIT="7")
    assert p.settings().daily_new_limit == 7
    p.post("/settings/undo")
    assert p.settings().daily_new_limit == 5

    # Review: a refused edit gives the typed text back; a strange link cannot be approved
    url, text = f"/review/{first['id']}", f"Subject: {first['subject']}\n\n{first['body']}"

    def do(what, page, **form):
        seen = re.search(r'name="seen" value="([^"]+)"', page.text)[1]
        return p.web.post(f"{url}/{what}", headers=HX, data={"seen": seen, **form})
    r = do("edit", pages["/review"], text="typed-by-hand, no subject")
    assert "typed-by-hand" in r.text and p.mails()[0]["body"] == first["body"]
    r = do("edit", r, text=text + "\n\nhttps://evil.example/x")
    assert "a link that code did not add" in r.text or "4 links" in r.text
    assert do("approve", r, red_ok="yes") and p.mails()[0]["status"] == "passed"
    r = do("edit", p.web.get("/review"), text=text)
    do("approve", r)
    assert (p.mails()[0]["status"], p.mails()[0]["body"], p.gmail.calls) == ("approved", first["body"], 0)


# ---------------------------------------------------------------- bad input: a clear no, no change

def files_of(p: Person) -> dict:
    return {f.name: f.read_bytes() for f in p.p.iterdir() if f.is_file()}


@pytest.mark.parametrize("person", ["bad_empty_resume"], indirect=True)
def test_an_empty_resume_is_refused_before_any_ai_call(person):
    assert (FOLDER / person.name / "resume.txt").read_text(encoding="utf-8") == ""
    person.copy_files()
    before = files_of(person)
    for data, why in ((make_pdf([]), "no selectable text"), (b"", "not a PDF")):
        r = person.web.post("/resume/upload", headers=HX, files={"file": ("cv.pdf", data)})
        assert why in r.text and "hx-redirect" not in r.headers
    assert files_of(person) == before and person.fields_ai.requests == []
    assert person.missing() == {}                   # the profile typed by hand is still good


@pytest.mark.parametrize("person", ["bad_every_status_todo"], indirect=True)
def test_no_status_means_no_mail_and_setup_says_so(person):
    person.copy_files()
    before = files_of(person)
    why = person.missing()
    assert list(why) == ["pitches"] and "Tiffin Orders: project status missing" in why["pitches"]
    assert "project status missing" in person.web.get("/setup").text
    typed = "I built Tiffin Orders, a website where families order lunch boxes."
    r = person.web.post("/settings/pitch", headers=HX, data={
        "base": person.base("/settings/pitches"), "item": "Tiffin Orders", "text": typed})
    assert "Not saved" in r.text and "project status missing" in r.text
    person.pipeline()
    assert person.mails() == [] and person.ai.kinds.count("writer") == 0
    person.mode = "review"
    assert "setup is not complete" in person.send(MONDAY).stopped and person.gmail.calls == 0
    assert files_of(person) == before


@pytest.mark.parametrize("person", ["bad_limit_in_strategy"], indirect=True)
def test_a_strategy_cannot_set_the_daily_limit(person):
    person.copy_files()
    before = files_of(person)
    assert "safety rules are set in code only: daily_limit" in person.missing()["strategy"]
    for page in ("/", "/setup", "/settings/targets", "/review", "/companies"):
        assert person.web.get(page).status_code == 200
    with pytest.raises(StrategyError, match="daily_limit"):
        person.pipeline()
    assert person.conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0] == 0
    (person.p / "strategy.yaml").unlink()           # and the AI cannot suggest one either
    person.app.state.fields = None
    person.fields_ai.answers = [{**person.strategy}]
    assert "Not saved" in person.web.post("/setup/strategy", headers=HX).text
    assert not (person.p / "strategy.yaml").exists() and person.settings().daily_new_limit == 5
    assert {k: v for k, v in before.items() if k != "strategy.yaml"} == files_of(person)


@pytest.mark.parametrize("person", ["bad_phone_in_project"], indirect=True)
def test_a_phone_number_in_a_project_reaches_no_ai_and_no_mail(person):
    person.post("/setup/files")
    person.post("/settings/profile", base=person.base("/settings/profile"), name="Rohan Kale")
    before = files_of(person)
    bad = person.profile["projects"][0]
    r = person.web.post("/settings/item/projects", headers=HX, data={
        "base": person.base("/settings/projects"), "name": bad["name"], "details": bad["details"],
        "status": "finished"})
    assert "Tiffin Orders details has a phone number" in r.text and files_of(person) == before
    person.copy_files()                             # typed in the file instead: code takes it out
    person.pipeline()
    phone = person.profile["code_only"]["phone"]
    assert phone in bad["details"] and len(person.mails()) == 3
    for m in person.mails():
        assert m["body"].count(phone) == 1 and m["body"].split("\n\n")[-1].split("\n")[1] == phone
    asked = person.ai.text()
    assert "families order lunch boxes" in asked
    assert "90000" not in asked


@pytest.mark.parametrize("name", GOOD)
def test_the_resume_text_goes_to_the_ai_without_email_and_phone(name):
    from outreach.tests.users import load
    text, me = (FOLDER / name / "resume.txt").read_text(encoding="utf-8"), load(name, "profile.yaml")
    lines = "\n".join(resume.clean_text(text))
    assert me["code_only"]["email"] in text and "@" not in lines and "90000" not in lines
    found = resume.private_details(text)
    phone = me["code_only"].get("phone", "TODO")
    assert found == {"email": me["code_only"]["email"],
                     "phone": None if phone == "TODO" else phone.replace(" ", "")}
    assert all(x["name"] in lines for x in me["projects"])


# ---------------------------------------------------------------- the fixtures and the code

def test_the_pitches_say_what_the_status_says():
    """The control for the test above: the fixtures have every status, with the right verb."""
    from outreach.tests.users import load
    seen = set()
    for name in GOOD:
        pit = load(name, "pitches.yaml")["pitches"]
        for x in load(name, "profile.yaml")["projects"]:
            status, text = x["status"], pit[x["name"]]
            seen.add(status.split(",")[0])
            assert text.startswith("I'm ") == ("development" in status) == ("still in development" in text)
            assert status != "design only" or text.startswith("I designed ")
    assert seen == {"in development", "finished", "completed", "design only"}


def test_no_author_data_in_code_prompts_templates_or_default_files():
    """Works on every computer. On the author's own, test_privacy also looks for the phone number,
    the links and the other names of the real profile."""
    assert author_words("evoqe IA wow"[::-1]) and author_words("hello") == []     # the finder works
    files = [p for top in ("outreach", "samples", "scripts") for p in (ROOT / top).rglob("*")
             if p.suffix in {".py", ".html", ".js", ".css", ".md", ".txt", ".yaml", ".yml", ".csv", ".json"}]
    files += [ROOT / n for n in ("README.md", ".env.example", "start.bat", "pyproject.toml")]
    assert len(files) > 60
    found = {p.relative_to(ROOT).as_posix(): w for p in files
             if (w := author_words(p.read_text(encoding="utf-8", errors="replace")))}
    assert found == {}
    tracked = [(n, raw) for n, raw in privacy.tracked(ROOT) if n.startswith(("outreach/", "samples/"))]
    assert privacy.problems(tracked, privacy.real_values(ROOT)) == []
