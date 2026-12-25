"""Rules that must work for any field, city and name (docs/GENERALIZE.md). Invented data only."""

import pytest
import yaml

from outreach import (approve, check, contact, db, pitches, read, scout, setup_check, strategy,
                      write)
from outreach.clean import address_city, make_rules, norm_city
from outreach.config import ROOT, Settings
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


