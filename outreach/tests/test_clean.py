import json
from pathlib import Path

import pytest

from outreach import db
from outreach.clean import code_score, load_rules, make_rules, run
from outreach.config import ConfigError, Settings
from outreach.find import import_file

DATA = Path(__file__).parent / "data"

REGION = ["Chennai", "Bengaluru", "Puducherry", "Coimbatore"]
DNC = ["VELQO", "HUM AI", "TAVIN Systems", "client-co.example"]


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "test.db")
    db.init_db(c)
    yield c
    c.close()


def rules(contacted=()):
    return make_rules(REGION, DNC, list(contacted))


def add(conn, name="Acme AI", domain="acme.example", city="Chennai", **fields):
    info = fields.pop("info", None)
    if info is not None:
        fields["import_json"] = json.dumps(info)
    return db.add_company(conn, name, domain, "manual", city=city, **fields)


def result(conn, cid):
    row = conn.execute("SELECT * FROM companies WHERE id = ?", (cid,)).fetchone()
    return row["stage"], row["reason"]


def clean_one(conn, contacted=(), **kw):
    cid = add(conn, **kw)
    run(conn, rules(contacted))
    return result(conn, cid)


def test_kept_plain_company(conn):
    assert clean_one(conn) == ("cleaned", None)


def test_no_website_dropped(conn):
    assert clean_one(conn, domain=None) == ("dropped", "no website")


def test_wrong_region_not_remote_dropped(conn):
    stage, reason = clean_one(conn, city="Mumbai")
    assert stage == "dropped" and "outside region" in reason


def test_wrong_region_but_remote_kept(conn):
    assert clean_one(conn, city="Pune", remote=1)[0] == "cleaned"


@pytest.mark.parametrize("city", ["Bangalore", "BENGALURU", "Pondicherry", "Kovai", "Madras"])
def test_city_aliases_kept(conn, city):
    assert clean_one(conn, city=city)[0] == "cleaned"


def test_city_unknown_held(conn):
    assert clean_one(conn, city=None) == ("held", "city unknown")


def test_city_found_in_address(conn):
    cid = add(conn, city=None, info={"address": "5 Beach Road, Pondicherry 605001"})
    run(conn, rules())
    row = conn.execute("SELECT stage, city FROM companies WHERE id = ?", (cid,)).fetchone()
    assert (row["stage"], row["city"]) == ("cleaned", "Puducherry")


def test_training_category_dropped(conn):
    stage, reason = clean_one(conn, category="Computer training school")
    assert stage == "dropped" and "training" in reason


def test_training_extra_category_held(conn):
    stage, reason = clean_one(conn, category="Software company",
                              info={"categories": ["Software company", "Coaching center"]})
    assert stage == "held" and "extra category is training" in reason


@pytest.mark.parametrize("city", ["Sholinganallur", "Siruseri", "Whitefield",
                                  "Electronic City", "Guindy"])
def test_suburb_city_kept(conn, city):
    assert clean_one(conn, city=city)[0] == "cleaned"


@pytest.mark.parametrize("address", [
    "Plot 4, SIPCOT IT Park, Siruseri, Kanchipuram 603103",
    "12, 2nd Main, Electronic City Phase 1, Bengaluru Urban 560100",
    "No 5, OMR, Chennai - 600119",
])
def test_outside_city_but_region_address_kept(conn, address):
    assert clean_one(conn, city="Kanchipuram", info={"address": address})[0] == "cleaned"


def test_street_named_after_city_does_not_count(conn):
    stage, reason = clean_one(conn, city="Mumbai",
                              info={"address": "14, Bangalore Road, Andheri, Mumbai 400053"})
    assert stage == "dropped" and "outside region" in reason
    assert clean_one(conn, name="B", domain="b.example", city=None,
                     info={"address": "Chennai Street, Pune"}) == ("held", "city unknown")


def test_drop_rules_run_before_hold_rules(conn):
    # city unknown (a hold) + training main category (a drop) -> dropped
    assert clean_one(conn, city=None, category="Coaching center")[0] == "dropped"
    # extra training category (a hold) + outside region (a drop) -> dropped
    stage, reason = clean_one(conn, name="Far Co", domain="far.example", city="Delhi",
                              info={"categories": ["Coaching center"]})
    assert stage == "dropped" and "outside region" in reason
    # fee text (a hold) + unpaid stipend (a drop) -> dropped
    assert clean_one(conn, name="Fee Co", domain="fee.example",
                     info={"description": "internship fee applies", "stipend": "unpaid"}) == \
        ("dropped", "unpaid")


def test_training_name_dropped(conn):
    assert clean_one(conn, name="Brightpath Training Institute")[0] == "dropped"


@pytest.mark.parametrize("name,desc", [
    ("Datawise", "AI training data platform for LLM teams"),
    ("Model Training Co", "We train custom models"),
    ("Trainwise AI", "Training data and evals"),
])
def test_training_words_alone_kept(conn, name, desc):
    stage, _ = clean_one(conn, name=name, category="Software company",
                         info={"description": desc})
    assert stage == "cleaned"


def test_pay_to_intern_dropped(conn):
    assert clean_one(conn, info={"stipend": "fee"}) == ("dropped", "pay-to-intern")


def test_unpaid_dropped(conn):
    assert clean_one(conn, info={"stipend": "unpaid"}) == ("dropped", "unpaid")


def test_fee_text_only_holds(conn):
    stage, reason = clean_one(conn, info={"description": "We charge no internship fee"})
    assert stage == "held" and "internship fee" in reason  # negation: a person decides


def test_pay_unknown_kept(conn):
    assert clean_one(conn, info={"description": "We build agents"})[0] == "cleaned"


@pytest.mark.parametrize("name", ["TAVIN Systems", "Tavin Systems Pvt. Ltd.", "HUM AI", "velqo"])
def test_do_not_contact_name_dropped(conn, name):
    assert clean_one(conn, name=name) == ("dropped", "do not contact (profile.yaml)")


def test_do_not_contact_domain_dropped(conn):
    assert clean_one(conn, name="Someone Else", domain="www.client-co.example")[0] == "dropped"


@pytest.mark.parametrize("name", ["Tavina Systems", "HUM AIR Travels", "VELQO Labs",
                                  "Wow Airlines"])
def test_look_alike_names_kept(conn, name):
    assert clean_one(conn, name=name)[0] == "cleaned"


def test_already_contacted_by_name_dropped(conn):
    contacted = [{"company": "Acme AI Pvt Ltd", "domain": ""}]
    assert clean_one(conn, contacted=contacted)[0] == "dropped"


def test_already_contacted_by_domain_dropped(conn):
    contacted = [{"company": "", "domain": "https://www.acme.example/"}]
    assert clean_one(conn, name="Renamed AI", contacted=contacted) == \
        ("dropped", "already contacted (contacted.csv)")


def test_code_score_values():
    assert code_score(None, None, None) is None
    assert code_score(1, None, None) == 2
    assert code_score(1, 1, 50) == 5
    assert code_score(0, 0, 500) == 0


def test_code_score_all_unknown_kept_as_null(conn):
    cid = add(conn)
    run(conn, rules())
    row = conn.execute("SELECT stage, code_score FROM companies WHERE id = ?", (cid,)).fetchone()
    assert (row["stage"], row["code_score"]) == ("cleaned", None)


def test_code_score_all_known_and_failing_dropped(conn):
    stage, reason = clean_one(conn, hiring=0, can_pay=0, team_size=500)
    assert stage == "dropped" and reason.startswith("code score 0")


def test_code_score_partly_known_kept(conn):
    cid = add(conn, hiring=0, can_pay=None, team_size=500)
    run(conn, rules())
    row = conn.execute("SELECT stage, code_score FROM companies WHERE id = ?", (cid,)).fetchone()
    assert (row["stage"], row["code_score"]) == ("cleaned", 0)


def test_no_city_stops_with_a_clear_message(tmp_path):
    assert Settings().region == []
    with pytest.raises(ConfigError, match="REGION"):
        load_rules([], tmp_path / "profile.yaml", tmp_path / "contacted.csv")


def test_missing_files_stop(tmp_path):
    contacted = tmp_path / "contacted.csv"
    contacted.write_text("company,domain,contact,channel,date\n", encoding="utf-8")
    with pytest.raises(FileNotFoundError, match="profile"):
        load_rules(REGION, tmp_path / "profile.yaml", contacted)
    profile = tmp_path / "profile.yaml"
    profile.write_text("do_not_contact: [VELQO]\n", encoding="utf-8")
    with pytest.raises(FileNotFoundError, match="contacted"):
        load_rules(REGION, profile, tmp_path / "gone" / "contacted.csv")
    assert "velqo" in load_rules(REGION, profile, contacted).block_names


def test_all_samples(conn):
    for source, file in [("outscraper", "outscraper.csv"), ("apify", "apify.json"),
                         ("maps", "maps.jsonl"), ("manual", "manual.csv")]:
        import_file(conn, source, DATA / file)
    counts = run(conn, rules())
    assert counts == {"moved": 8, "dropped": 10, "held": 2}
    assert run(conn, rules()) == {"moved": 0, "dropped": 0, "held": 0}  # rerun does nothing


@pytest.mark.parametrize("address, city", [
    ("10 Fleet St, London EC1A 1BB, UK", "London"), ("Marienplatz 1, 80331 München", "München"),
    ("Av. Paulista 1, São Paulo - SP, 01310", "São Paulo"),
    ("100 King St W, Toronto, ON M5X 1A9", "Toronto"), ("2 Guindy, Chennai - 600119", "Chennai")])
def test_addresses_of_any_country_name_their_city(address, city):
    from outreach.clean import address_city, norm_city
    assert address_city(address, {norm_city(city)}) == norm_city(city)
    assert address_city("London Road, Leeds LS1 4AP", {"london"}) is None


@pytest.mark.parametrize("blocked, found", [("株式会社サクラ", "株式会社サクラ"),
                                            ("Müller GmbH", "Mu\u0308ller")])
def test_do_not_contact_works_in_every_alphabet(blocked, found):
    from outreach.find import norm_name
    rules = make_rules(["Berlin"], [blocked], [])
    assert norm_name(found) and norm_name(found) in rules.block_names
