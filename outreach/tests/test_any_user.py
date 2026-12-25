"""Rules that must work for any field, city and name (docs/GENERALIZE.md). Invented data only."""

import json
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest
import yaml

from outreach import (approve, autosend, check, contact, db, pitches, read, scout, send,
                      setup_check, strategy, write)
from outreach.clean import address_city, make_rules, norm_city
from outreach.config import LOCAL, ROOT, ConfigError, Settings, load_settings
from outreach.tests import test_strategy
from outreach.tests.fakes import BODY, seed

OTHERS = ["Design Tree Studio", "Precision Motion Pvt Ltd", "Website Kart", "Insight Labs",
          "Motion", "TCS", "Zepto"]


# ---------------------------------------------------------------- G2: other companies' names

@pytest.mark.parametrize("text", [
    "Your site says you design logos for small shops.", "Precision parts must be hard to check.",
    "Keeping motion smooth on a mobile website sounds hard.", "Mobile App Design Reviews",
    "I imagine turning an insight into a creative brief is the tricky part."])
def test_a_normal_word_is_not_another_company(text):
    assert [c for c in OTHERS if check.names_company(c, text)] == []


@pytest.mark.parametrize("text, who", [
    ("Your site says design tree studio made this.", "Design Tree Studio"),
    ("This sounds harder than at Precision.", "Precision Motion Pvt Ltd"),
    ("I imagine precision motion has it too.", "Precision Motion Pvt Ltd"),
    ("It must be like what Zepto does.", "Zepto"), ("It must be like Motion.", "Motion")])
def test_a_name_is_still_another_company(text, who):
    assert [c for c in OTHERS if check.names_company(c, text)] == [who]


# ---------------------------------------------------------------- G3, G4, G5: the user's pitches

def item_of(name, details, *others):
    ap = {"projects": [{"name": name, "status": "finished", "details": details},
                       *[{"name": o, "status": "finished", "details": "x"} for o in others]]}
    return pitches.work_items(ap)[name.lower()], ap


@pytest.mark.parametrize("name, details, pitch, others", [
    ("Sales Board", "charts", "I built Sales Board, a dashboard with weather data on a website.",
     ["Weather Dashboard", "College Website"]),
    ("Shop Site", "ASP.NET and Socket.io", "I built Shop Site with ASP.NET, Next.js and Socket.io.", []),
    ("Sales Board", "50k rows, 10k orders", "I built Sales Board on 50k rows and 10k orders.", []),
    ("Reel", "4K video", "I made Reel, a 4K video for a shop.", [])])
def test_true_pitches_of_other_fields_are_accepted(name, details, pitch, others):
    item, ap = item_of(name, details, *others)
    assert pitches.pitch_problem(name, pitch, item, ap) is None


@pytest.mark.parametrize("text, why", [
    ("I built Sales Board, like my Weather Dashboard.", "other work"),
    ("I built Sales Board, like my weather dashboard.", "other work"),
    ("I built Sales Board, see socket.io/evil for more.", "a link"),
    ("I built Sales Board, see my-socket.io for more.", "a link"),
    ("I built Sales Board, see asha.dev for more.", "a link")])
def test_other_work_and_links_are_still_refused(text, why):
    item, ap = item_of("Sales Board", "charts", "Weather Dashboard")
    assert why in pitches.pitch_problem("Sales Board", text, item, ap)


@pytest.mark.parametrize("text", [
    "₹15000", "Rs. 15000", "rupees 5000", "5000 rupees", "€500", "500 euros", "£900", "900 GBP",
    "$ 500", "15k per month", "15k/month", "a stipend of 15k", "salary is about 20 k", "3 lakhs per annum",
    "3 LPA", "20k stipend"])
def test_pay_is_seen_in_every_currency(text):
    assert check._PAY.search(f"I would like {text}.")


@pytest.mark.parametrize("text", [
    "50k rows", "10k orders a day", "4K video", "2 lakh records", "a load of 10 pounds",
    "a paid internship, and I cleaned 50k rows", "3 thousand users"])
def test_big_numbers_are_not_pay(text):
    assert not check._PAY.search(f"It has {text}.")


# ---------------------------------------------------------------- G6: names in the signature

@pytest.mark.parametrize("old", ["Asha R.", "P. V. S. N. Raju Kumar", "Ravi Jr.", "ஆஷா ர.", "Asha Rao"])
def test_every_name_gets_the_new_signature(tmp_path, old):
    conn = db.connect(tmp_path / "t.db")
    db.init_db(conn)
    (mid,) = seed(conn, body=BODY.removesuffix("Asha") + old + "\nGitHub: https://github.com/a")
    new = {"name": old, "github": "https://github.com/b"}
    assert approve.resign(conn, new, Settings())["by_hand"] == []
    body = conn.execute("SELECT body FROM mails WHERE id = ?", (mid,)).fetchone()[0]
    assert body.endswith(write.signature(new, Settings())) and "github.com/a" not in body


# ---------------------------------------------------------------- G7: cities

@pytest.mark.parametrize("chosen, address", [
    ("Gurgaon", "DLF Phase 2, Gurugram, Haryana 122002"), ("Gurugram", "Sector 44, Gurgaon"),
    ("Bombay", "Bandra, Mumbai 400050"), ("Delhi", "Connaught Place, New Delhi 110001"),
    ("Mysore", "Mysuru, Karnataka"), ("Kochi", "Infopark, Cochin 682030"),
    ("Munich", "Marienplatz 1, 80331 München"), ("Hyderabad", "Secunderabad 500003"),
    ("Pune", "Pimpri-Chinchwad, Maharashtra"), ("Pimpri-Chinchwad", "Hinjewadi, Pune 411057")])
def test_a_city_is_found_under_its_other_names(chosen, address):
    region = make_rules([chosen], [], []).region
    assert norm_city(chosen) in region and address_city(address, region)
    assert address_city("Mumbai Road, Nagpur 440001", region) is None


# ---------------------------------------------------------------- G12, G13: examples from more than one trade

def test_the_prompts_have_no_field_or_project_a_small_model_could_copy():
    assert "ai_agents" not in scout.SYSTEM and "use only ids" in scout.SYSTEM
    assert "voice agents" not in write.SYSTEM
    mails = [p.read_text(encoding="utf-8") for p in sorted((ROOT / "samples").glob("*.txt"))]
    assert len(mails) >= 3 and sum("Computer Science" in m for m in mails) <= 1


# ---------------------------------------------------------------- G14, G15: what a website says

@pytest.mark.parametrize("text", [
    "We manufacture hydraulic cylinders for tractors in Coimbatore.",
    "We analyse footfall for 120 shops across the city.",
    "Kite Studio crafts brand identities for small bakeries.",
    "We have supplied brake parts to garages since 1998."])
def test_a_sentence_of_any_trade_is_picked(text):
    page = read.Page("https://x.example/", "home", True, text)
    (s,) = read.pick_sentences([page], read.keyword_pattern([]))
    assert s.does and s.score > 0


@pytest.mark.parametrize("text, pays", [
    ("We have supplied 40 OEMs since 1998 from one plant.", True),
    ("Clients: Harbor Mills, Tiny Oven and North Garage.", True),
    ("We serve more than 300 clients in three states.", True),
    ("We supply good parts to people who care about parts.", False),
    ("Our clients say \"we served 40 cakes\" and smile.", False),
    ("We work with US investors every day of the week here.", True)])
def test_customers_of_any_trade_count_as_can_pay(text, pays):
    page = read.Page("https://x.example/", "home", True, text)
    assert read.pay_signal("Harbor Forge", [page]) == (text if pays else None)


# ---------------------------------------------------------------- G16, G17: people

@pytest.mark.parametrize("role, wanted", [
    ("Creative Director", "design lead"), ("Principal Designer", "Design Lead"),
    ("Proprietor", "founder"), ("Managing Partner", "founder"), ("Data Analyst", "data analyst"),
    ("Workshop Supervisor", "workshop supervisor"), ("Senior Designer", "senior designer")])
def test_roles_of_other_trades_are_seen(role, wanted):
    assert contact._role_line(role) and contact.role_fits(role, [wanted], 20) is not None


@pytest.mark.parametrize("name, email", [
    ("S Ramesh", "ramesh@x.example"), ("K. Ramesh", "kramesh@x.example"),
    ("A. P. Kumar", "kumar@x.example"), ("Zoë Müller", "zoe.muller@x.example"),
    ("O'Brien Lee", "obrien@x.example"), ("Ramesh K", "ramesh@x.example"),
    ("Asha Rao", "asha@x.example")])
def test_names_with_initials_and_accents(name, email):
    assert contact._name_like(name) and contact._local_matches(email, name)


@pytest.mark.parametrize("line", ["Our team", "A B", "S. K.", "Contact", "MEET THE TEAM", "Plan B 2",
                                  "We make chairs", "iPhone App"])
def test_other_lines_are_not_names(line):
    assert not contact._name_like(line)


# ---------------------------------------------------------------- G18, G19, G22: the user's own words

def test_us_the_country_is_not_we():
    assert check.we_problem("I built it for two US clients.", "x") is None
    assert check.we_problem("Come and join us for a call.", "x")
    assert check.we_problem("Our tool is fast.", "x")


@pytest.mark.parametrize("status, about, ok", [
    ("5th semester, 3rd year", "I'm a third-year student looking for a paid internship.", True),
    ("Year 3", "I'm a third-year student looking for a paid internship.", True),
    ("III year", "I'm a 3rd year student looking for a paid internship.", True),
    ("5th semester", "I'm a third-year student looking for a paid internship.", True),
    ("second year", "I'm a third-year student looking for a paid internship.", False),
    ("second year", "I won first prize and want a paid internship.", True),
    ("final year", "I'm a second-year student looking for a paid internship.", False)])
def test_the_year_is_read_next_to_the_word_year(status, about, ok):
    p = pitches.Pitches(pitches={}, about_me=about, questions=["Could we talk?"])
    bad = pitches.fixed_problems(p, {"education": {"status": status}, "awards": "3 3rd 1"})
    assert not any("year" in b for b in bad) == ok, bad


@pytest.mark.parametrize("status, verb", [
    ("finished", "fabricated"), ("finished", "programmed"), ("finished", "coded"),
    ("finished", "trained"), ("finished", "analysed"), ("finished", "analyzed"),
    ("in development", "'m programming"), ("in development", "'m fabricating")])
def test_doing_words_of_other_trades(status, verb):
    ap = {"projects": [{"name": "Rover Arm", "status": status, "details": "an arm"}]}
    text = f"I{'' if verb[0] == chr(39) else ' '}{verb} Rover Arm, an arm. It is still in development."
    assert pitches.pitch_problem("Rover Arm", text, pitches.work_items(ap)["rover arm"], ap) is None


# ---------------------------------------------------------------- G8: portfolio, at most 3 links

LI, GH, PF = ("https://www.linkedin.com/in/anu", "https://github.com/anu", "https://anu.example.com/work")


@pytest.mark.parametrize("links, off, shown", [
    ({"linkedin": LI, "portfolio": PF}, {}, [LI, PF]),                          # a designer
    ({"linkedin": LI, "github": GH, "portfolio": PF}, {}, [LI, GH]),            # never a 4th link
    ({"linkedin": LI, "github": GH, "portfolio": PF}, {"sign_github": False}, [LI, PF]),
    ({"linkedin": LI, "github": GH, "portfolio": PF}, {"sign_linkedin": False}, [GH, PF]),
    ({"portfolio": "http://anu.example.com"}, {}, []), ({"portfolio": "TODO"}, {}, [])])
def test_a_portfolio_link_and_never_more_than_three(links, off, shown):
    p, s = {"name": "Anu", **links}, Settings(**off)
    sign = write.signature(p, s)
    assert write._URL.findall(sign) == shown
    body = f"Hi\n\nMy resume: https://x.example/cv.pdf\n\n{write.OPT_OUT}\n\n{sign}"
    assert write.link_problem(body, {"https://x.example/cv.pdf", *shown}) is None
    if len(links) == 3 and not off:
        assert any("Portfolio is left out" in x for x in write.signature_problems(p, s))


def test_a_new_portfolio_reaches_the_waiting_mails(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    db.init_db(conn)
    seed(conn, body=BODY.removesuffix("Asha") + "Anu")
    for link in (PF, "https://anu.example.com/new"):
        assert approve.resign(conn, {"name": "Anu", "portfolio": link}, Settings())["updated"] == 1
        assert approve.load(conn, 1)["body"].endswith(f"Anu\nPortfolio: {link}")


# ---------------------------------------------------------------- G9: a job stands for a project

JOB = {"name": "Anu", "code_only": {"email": "anu@mail.example"}, "skills": ["Welding"],
       "experience": [{"company": "Harbor Garage", "role": "Intern", "status": "past role",
                       "facts": ["Repaired 12 pumps"]}]}


def job_field(**support):
    return {"version": 1, "fields": [{**test_strategy.field(), "supported_by": {
        "skills": ["Welding"], **support}, "best_projects": ["Harbor Garage"]}]}


def test_a_job_can_stand_in_for_a_project():
    s = strategy.parse_strategy(job_field(experience=["Harbor Garage"]), JOB)
    pt = pitches.Pitches(pitches={"Harbor Garage": "I worked on 12 pumps at Harbor Garage."},
                         about_me="I want a paid internship.", questions=["Could we talk?"])
    ap = strategy.allowed_profile(JOB)
    assert pitches.choose(None, s.fields[0], ap, pt)[2] == "I worked on"
    bad = pt.model_copy(update={"pitches": {"Harbor Garage": "I built 12 pumps at Harbor Garage."}})
    assert "I worked on" in pitches.choose(None, s.fields[0], ap, bad)          # the same verb check
    assert scout.build_side(JOB, s).project_names() == {"Harbor Garage"}


@pytest.mark.parametrize("support, profile", [
    ({}, JOB), ({"experience": ["Harbor Garage"]},
                {**JOB, "experience": [{"company": "Harbor Garage", "facts": ["TODO"]}]})])
def test_a_field_still_needs_real_work(support, profile):
    with pytest.raises(strategy.StrategyError):
        strategy.parse_strategy(job_field(**support), profile)


# ---------------------------------------------------------------- G11, G21: Setup says what is missing

def missing(tmp_path, profile, pt="", **kw):
    (tmp_path / "private").mkdir(exist_ok=True)
    for name, text in (("profile.yaml", yaml.safe_dump(profile)), ("pitches.yaml", pt), ("contacted.csv", "company\n")):
        (tmp_path / "private" / name).write_text(text, encoding="utf-8")
    return setup_check.missing(Settings(**kw), tmp_path)


def test_setup_accepts_a_job_and_names_why_a_pitch_is_not_usable(tmp_path):
    pt = "about_me: I want a paid internship.\nquestions: [\"Could we talk?\"]\npitches:\n"
    gone = missing(tmp_path, JOB, pt + "  Harbor Garage: I built 12 pumps at Harbor Garage.\n")
    assert "profile" not in gone
    assert "Harbor Garage" in gone["pitches"] and "I worked on" in gone["pitches"]
    assert "pitches" not in missing(tmp_path, JOB, pt + "  Harbor Garage: I worked on 12 pumps at Harbor Garage.\n")
    two = {**JOB, "projects": [{"name": "Rover Arm", "details": "an arm"}]}
    gone = missing(tmp_path, two, pt + "  Rover Arm: I built Rover Arm.\n")
    assert "Rover Arm: project status missing" in gone["pitches"] and "Harbor Garage: pitch is TODO" in gone["pitches"]


def test_lm_studio_without_a_model_is_not_done(tmp_path):
    lm = {"llm_provider": "lmstudio"}
    assert "LM Studio" in missing(tmp_path, JOB, **lm)["ai"]
    assert "ai" not in missing(tmp_path, JOB, **lm, lmstudio_model="some/model")


# ---------------------------------------------------------------- G10: the user's time zone

@pytest.fixture
def zone():
    before = LOCAL.zone

    def use(name):
        LOCAL.zone = ZoneInfo(name)
        return Settings(time_zone=name)
    yield use
    LOCAL.zone = before


def test_the_sending_window_and_the_day_are_in_the_users_zone(zone):
    now = datetime(2026, 12, 21, 4, 30, tzinfo=timezone.utc)        # 10:00 in India, 05:30 in Berlin
    assert send.window_problem(zone("Asia/Kolkata"), now) is None
    assert "05:30" in send.window_problem(zone("Europe/Berlin"), now)
    assert "Sunday" in send.window_problem(zone("America/New_York"), now)       # still Sunday there


@pytest.mark.parametrize("computer, start, first", [
    ("Asia/Kolkata", "2026-12-22T09:40:00", "Monday"), ("Europe/Berlin", "2026-12-22T05:10:00", "Monday"),
    ("America/Los_Angeles", "2026-12-21T20:10:00", "Sunday")])
def test_the_windows_task_starts_at_the_same_moment(zone, monkeypatch, tmp_path, computer, start, first):
    monkeypatch.setattr(autosend, "get_localzone", lambda: ZoneInfo(computer))
    s, now = zone("Asia/Kolkata"), datetime(2026, 12, 21, 10, 0, tzinfo=LOCAL)
    xml = autosend.task_xml(tmp_path, s, now)
    assert f"<StartBoundary>{start}</StartBoundary>" in xml and f"<DaysOfWeek><{first} />" in xml
    assert xml.count("day />") == 5
    note = autosend.zone_note(s, now)
    assert note is None if computer == "Asia/Kolkata" else "Asia/Kolkata" in note
    answer = json.dumps({"args": autosend.ARGS, "state": "Ready", "next": start[:16].replace("T", " "), "last": "", "result": 0})
    seen = autosend.Windows(tmp_path, lambda a: (0, answer)).status()
    assert seen["next"] == "2026-12-22 09:40" and seen["last"] is None          # shown in the user's time


@pytest.mark.parametrize("bad", ["Mars/Base", "IST please", "../etc/passwd"])
def test_an_unknown_zone_is_refused_in_plain_words(tmp_path, bad):
    (tmp_path / ".env").write_text(f"TIME_ZONE={bad}\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="like Asia/Kolkata"):
        load_settings(tmp_path / ".env", {})


# ---------------------------------------------------------------- G23, G27

def test_a_tamil_name_does_not_stop_a_command(monkeypatch):
    import importlib
    import io
    import sys

    import outreach
    out = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")          # a pipe on Windows
    monkeypatch.setattr(sys, "stdout", out)
    importlib.reload(outreach)
    print("\u0b95\u0bbe\u0bb0\u0bcd", file=sys.stdout, flush=True)
    assert out.buffer.getvalue().startswith(b"????")


def test_setup_and_readme_say_windows_and_english_only():
    for name in ("README.md", "outreach/dashboard/templates/setup.html"):
        text = (ROOT / name).read_text(encoding="utf-8").replace("*", "").lower()
        assert "windows" in text and "english only" in text, name


# ---- found with the 8 invented users (test_users.py)

@pytest.mark.parametrize("name, role, email", [
    ("Nisha Iyer", "Creative Director", "nisha@kite.example"),
    ("Farah Khan", "Data Analyst", "farah@kite.example"),
    ("K. Selvam", "Managing Partner", "selvam@kite.example"),
    ("Dr. Anil Joshi", "Founder", "anil@kite.example"),
    ("S. Asha Rao", "Founder", "asha@kite.example"),
    ("Mrs. Tara Shah", "Director Operations", "tara@kite.example")])
def test_a_title_or_a_role_of_two_words_does_not_hide_the_person(name, role, email):        # G28, G29
    sc = contact.scan_html(f"<div><h3>{name}</h3><p>{role}</p><a href='mailto:{email}'>{email}</a></div>",
                           "https://kite.example/team")
    assert [(f.name, f.role) for f in sc.found] == [(name, role)]


def test_a_role_line_is_never_a_person():                                                    # G28
    sc = contact.scan_html("<p>Creative Director</p><p>Head of Sales</p><p>Asha Rao</p><p>Lead Analyst</p>",
                           "https://kite.example/team")
    assert [(p.name, p.role) for p in sc.people] == [("Asha Rao", "Lead Analyst")]
    assert not contact._local_matches("mrsmith@kite.example", "Mrs. Tara Shah")


@pytest.mark.parametrize("wanted", ["proprietor", "owner", "CEO", "founder", "managing partner"])
@pytest.mark.parametrize("role", ["Owner", "Proprietor", "Managing Partner", "Co-founder", "CEO"])
def test_every_word_for_the_owner_means_the_owner(wanted, role):                             # G30
    assert contact.role_fits(role, [wanted], 20) == 0
    assert contact.role_fits("Sales partner", [wanted], 20) is None
