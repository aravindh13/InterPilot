import json
from pathlib import Path

import pytest

from outreach import db
from outreach.find import import_file, norm_name, site_key

DATA = Path(__file__).parent / "data"


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "test.db")
    db.init_db(c)
    yield c
    c.close()


def _write(tmp_path, name, rows):
    p = tmp_path / name
    p.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    return p


@pytest.mark.parametrize("source,file,expected", [
    ("outscraper", "outscraper.csv", (7, 6, 0, 1)),
    ("apify", "apify.json", (6, 5, 0, 1)),
    ("maps", "maps.jsonl", (6, 5, 0, 1)),
    ("manual", "manual.csv", (6, 5, 0, 1)),
])
def test_each_sample_imports(conn, source, file, expected):
    c = import_file(conn, source, DATA / file)
    assert (c.read, c.added, c.duplicate, c.bad) == expected
    assert all(r["stage"] == "new" for r in conn.execute("SELECT stage FROM companies"))


def test_same_domain_in_two_files_is_duplicate(conn):
    import_file(conn, "outscraper", DATA / "outscraper.csv")
    c = import_file(conn, "apify", DATA / "apify.json")  # Agentloop AI again, other URL form
    assert (c.added, c.duplicate) == (4, 1)
    rows = conn.execute("SELECT * FROM companies WHERE domain = 'agentloop.example'").fetchall()
    assert len(rows) == 1 and rows[0]["source"] == "outscraper"


def test_same_file_twice_adds_nothing(conn):
    first = import_file(conn, "outscraper", DATA / "outscraper.csv")
    again = import_file(conn, "outscraper", DATA / "outscraper.csv")
    assert again.added == 0
    assert again.duplicate == first.added  # rows without a website are deduped too


def test_bad_row_reported_with_line_and_rest_imported(conn):
    c = import_file(conn, "maps", DATA / "maps.jsonl")
    assert c.bad == 1 and c.problems[0].startswith("line 5: broken JSON")
    c = import_file(conn, "outscraper", DATA / "outscraper.csv")
    assert c.problems == ["line 7: no company name"]
    c = import_file(conn, "apify", DATA / "apify.json")
    assert c.problems == ["item 6: not an object"]


@pytest.mark.parametrize("url", [
    "https://www.linkedin.com/company/acme", "https://in.linkedin.com/company/acme",
    "https://www.justdial.com/Chennai/Acme", "https://facebook.com/acme",
    "https://m.facebook.com/acme", "https://www.instagram.com/acme",
    "https://maps.google.com/?cid=1", "https://www.google.com/maps/place/Acme",
    "https://maps.app.goo.gl/abc", "https://goo.gl/maps/abc", "https://g.page/acme",
    "not a url", "", None,
])
def test_not_a_company_website(url):
    assert site_key(url) is None


def test_site_key_cleans_domain():
    assert site_key("HTTPS://WWW.Acme.example:443/about?x=1") == "acme.example"
    assert site_key("acme.example") == "acme.example"
    assert site_key("https://google.example") == "google.example"


def test_shared_hosts_keep_companies_apart(conn, tmp_path):
    rows = [
        {"title": "Alpha", "web_site": "https://jo.wixsite.com/alpha"},
        {"title": "Beta", "web_site": "https://jo.wixsite.com/beta"},
        {"title": "Gamma", "web_site": "https://sites.google.com/view/gamma/home"},
        {"title": "Delta", "web_site": "https://sites.google.com/view/delta"},
        {"title": "Eps", "web_site": "https://dev.github.io/eps"},
        {"title": "Zeta", "web_site": "https://dev.github.io/zeta"},
        {"title": "Gamma again", "web_site": "https://sites.google.com/view/gamma/about"},
    ]
    c = import_file(conn, "maps", _write(tmp_path, "shared.jsonl", rows))
    assert (c.added, c.duplicate) == (6, 1)
    assert site_key("https://sites.google.com/view/gamma") == "sites.google.com/view/gamma"


def test_outscraper_old_site_column(conn, tmp_path):
    p = tmp_path / "old.csv"
    p.write_text("name,site,full_address,city\nOldco,https://oldco.example,\"1 Rd, Chennai\","
                 "Chennai\n", encoding="utf-8")
    import_file(conn, "outscraper", p)
    row = conn.execute("SELECT * FROM companies").fetchone()
    assert row["domain"] == "oldco.example"
    assert json.loads(row["import_json"])["address"] == "1 Rd, Chennai"


def test_no_emails_or_phones_saved(conn):
    for source, file in [("outscraper", "outscraper.csv"), ("apify", "apify.json"),
                         ("maps", "maps.jsonl"), ("manual", "manual.csv")]:
        import_file(conn, source, DATA / file)
    dump = "\n".join(conn.iterdump())
    assert "@" not in dump and "+91" not in dump


def test_manual_values(conn):
    import_file(conn, "manual", DATA / "manual.csv")
    get = lambda n: conn.execute("SELECT * FROM companies WHERE name = ?", (n,)).fetchone()
    cloud = get("Cloudnine Agents")
    assert (cloud["remote"], cloud["hiring"], cloud["can_pay"], cloud["team_size"]) == \
        (1, 1, 1, 30)
    half = get("Halfknown AI")
    assert (half["hiring"], half["can_pay"], half["team_size"]) == (1, None, None)


def test_norm_name_whole_words():
    assert norm_name("TAVIN Systems Pvt. Ltd.") == "tavin systems"
    assert norm_name("Tavina Systems") != norm_name("TAVIN Systems")
    assert norm_name("R&D Labs LLP") == "r and d labs"


@pytest.mark.parametrize("name, data, word", [
    ("old.csv", "name,website\nCaf\u00e9 Soft,cafe.example\n".encode("cp1252"), "UTF-8"),
    ("bad.json", b"{not json", "could not be read"), ("gone.csv", None, "could not be read")])
def test_a_file_that_cannot_be_read_ends_with_one_line(tmp_path, monkeypatch, capsys, name, data, word):  # B27
    from outreach import config, find
    monkeypatch.setattr(config, "load_settings", lambda *a: config.Settings(
        db_path=tmp_path / "t.db", log_path=tmp_path / "log.jsonl"))
    if data is not None:
        (tmp_path / name).write_bytes(data)
    find.main(["--source", "manual", str(tmp_path / name)])
    out = capsys.readouterr().out
    assert out.startswith("stopped: ") and word in out and len(out.splitlines()) == 1
