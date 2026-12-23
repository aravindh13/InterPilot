"""The signature and the link rule: code adds every link, at most 3, and nothing else may."""

import copy

import pytest

from outreach import approve, db, write
from outreach.config import Settings
from outreach.strategy import parse_strategy
from outreach.tests.fakes import BODY, LINK, seed
from outreach.tests.test_write import ML, PROFILE, field

LI, GH = "https://www.linkedin.com/in/asha-rao", "https://github.com/asha-rao"
P = {**copy.deepcopy(PROFILE), "name": "Asha Rao", "linkedin": LI, "github": GH}
STRAT = parse_strategy({"version": 1, "fields": [field(resume_link=LINK), ML]}, PROFILE)
SIGN = f"Asha Rao\n9999911111\nLinkedIn: {LI}\nGitHub: {GH}"
LINKS = {LINK, LI, GH}
FULL = BODY.removesuffix("Aravind") + SIGN


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "t.db")
    db.init_db(c)
    return c


def row(conn, mid=1):
    return approve.load(conn, mid)


def test_code_adds_the_signature_and_the_three_links():
    body, not_ready = write.assemble("Hi team,", STRAT.fields[0], P, Settings())
    assert not_ready is None
    assert body.endswith(f"My resume: {LINK}\n\n{write.OPT_OUT}\n\n{SIGN}")
    assert write.code_links(P, STRAT, Settings()) == LINKS
    assert write.link_problem(body, LINKS) is None


@pytest.mark.parametrize("off, gone", [("sign_phone", "9999911111"), ("sign_linkedin", LI),
                                       ("sign_github", GH)])
def test_each_line_can_be_switched_off_but_never_the_name(off, gone):
    s = Settings(**{off: False})
    text = write.signature(P, s)
    assert gone not in text and len(text.splitlines()) == 3 and text.startswith("Asha Rao\n")
    assert gone not in write.code_links(P, STRAT, s)


@pytest.mark.parametrize("bad", ["http://github.com/a", "github.com/a", "javascript:alert(1)",
                                 "https://github.com/a https://evil.example/b", "https://x"])
def test_a_link_that_is_not_https_is_left_out_and_reported(bad):
    p = {**P, "github": bad}
    assert "GitHub" not in write.signature(p)
    assert any("GitHub" in x for x in write.signature_problems(p))
    assert write.signature_problems(P) == []


@pytest.mark.parametrize("body, why", [
    (FULL + "\nGitHub: https://github.com/other", "max 3"),
    (FULL.replace(GH, "https://evil.example/x"), "not in your profile"),
    (BODY + "\nsee https://evil.example/x", "code did not add"),
    (BODY.replace("word word", f"word {GH} word", 1), "code did not add"),
    (BODY.replace("https", "http"), "code did not add")])
def test_a_fourth_or_unknown_link_is_refused_at_approval(conn, body, why):
    seed(conn, body=body)
    assert why in write.link_problem(body, LINKS)
    with pytest.raises(approve.Refused):
        approve.approve(conn, 1, "v1", links=LINKS)
    assert row(conn)["status"] == "passed"


def test_a_hand_edit_may_keep_codes_links_and_nothing_else(conn):
    seed(conn, body=FULL)
    m = row(conn)
    assert not [r for r in approve.hand_problems(conn, m, m["subject"], FULL, LINKS)
                if "link" in r]
    red = approve.hand_problems(conn, m, m["subject"], FULL.replace(LI, "https://a.example/x"),
                                LINKS)
    assert any(r.startswith("RED") and "link" in r for r in red)


def test_resign_by_code_removes_approval_and_a_second_run_changes_nothing(conn):
    seed(conn, status="approved")
    seed(conn)
    out = approve.resign(conn, P, Settings())
    assert out == {"updated": 2, "approval_removed": 1, "by_hand": []}
    m = row(conn)
    assert m["body"] == FULL and m["status"] == "passed" and m["approved_hash"] is None
    approve.approve(conn, 1, "v1", links=LINKS)
    assert approve.resign(conn, P, Settings())["updated"] == 0
    assert row(conn)["status"] == "approved"            # same text: the approval stays


def test_resign_leaves_sent_empty_and_hand_changed_mails(conn):
    sent = seed(conn, status="approved")[0]
    with conn:
        conn.execute("UPDATE mails SET status = 'sent'")
    empty = seed(conn, body="")[0]
    by_hand = [seed(conn, body=BODY + "\nP.S. I am in Chennai next week.")[0],
               seed(conn, body=BODY.replace(write.OPT_OUT, "No pressure."))[0]]
    before = [row(conn, i)["body"] for i in (sent, empty, *by_hand)]
    assert approve.resign(conn, P, Settings()) == {"updated": 0, "approval_removed": 0,
                                                   "by_hand": by_hand}
    assert [row(conn, i)["body"] for i in (sent, empty, *by_hand)] == before


def test_no_name_means_not_ready_until_there_is_one(conn):
    nameless = {**P, "name": "TODO"}
    body, flag = write.assemble("Hi team,", STRAT.fields[0], nameless)
    assert flag == write.NOT_READY_NAME
    seed(conn, body=body, not_ready=flag)
    assert approve.resign(conn, nameless)["updated"] == 0
    approve.relink(conn, STRAT)
    assert row(conn)["not_ready"] == flag               # a resume link does not hide it
    assert approve.resign(conn, P)["updated"] == 1
    assert row(conn)["not_ready"] is None and row(conn)["body"].endswith(SIGN)
