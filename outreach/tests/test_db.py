import re
import sqlite3
from datetime import datetime
from pathlib import Path

import pytest

from outreach import db


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "test.db")
    db.init_db(c)
    yield c
    c.close()


def _contact(conn, company_id, rank, email):
    with conn:
        return conn.execute(
            "INSERT INTO contacts (company_id, email, source_url, rank) VALUES (?, ?, ?, ?)",
            (company_id, email, "https://acme.ai/team", rank),
        ).lastrowid


def _mail(conn, contact_id, kind="first"):
    with conn:
        conn.execute(
            "INSERT INTO mails (contact_id, kind, subject, body, status) "
            "VALUES (?, ?, 's', 'b', 'drafted')",
            (contact_id, kind),
        )


def test_every_table_created_and_init_twice_is_safe(conn):
    db.init_db(conn)  # second time
    names = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert set(db.TABLES) <= names


def test_foreign_keys_on(conn):
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    with pytest.raises(sqlite3.IntegrityError):
        _contact(conn, 999, 1, "a@nowhere.ai")


def test_same_domain_cannot_be_added_twice(conn):
    db.add_company(conn, "Acme", "acme.ai", "manual")
    with pytest.raises(sqlite3.IntegrityError):
        db.add_company(conn, "Acme Labs", "WWW.Acme.ai", "outscraper")


def test_company_cannot_have_third_contact(conn):
    cid = db.add_company(conn, "Acme", "acme.ai", "manual")
    _contact(conn, cid, 1, "a@acme.ai")
    _contact(conn, cid, 2, "b@acme.ai")
    for rank in (1, 2, 3):
        with pytest.raises(sqlite3.IntegrityError):
            _contact(conn, cid, rank, f"c{rank}@acme.ai")


def test_contact_cannot_get_two_first_mails(conn):
    cid = db.add_company(conn, "Acme", "acme.ai", "manual")
    contact = _contact(conn, cid, 1, "a@acme.ai")
    _mail(conn, contact)
    with pytest.raises(sqlite3.IntegrityError):
        _mail(conn, contact)
    with pytest.raises(sqlite3.IntegrityError):
        _mail(conn, contact, kind="First")  # typo cannot get around the rule


def test_illegal_stage_move_refused(conn):
    cid = db.add_company(conn, "Acme", "acme.ai", "manual")
    with pytest.raises(ValueError, match="illegal move"):
        db.move(conn, cid, "scouted")  # skips cleaned and read
    db.drop(conn, cid, "training institute")
    with pytest.raises(ValueError, match="illegal move"):
        db.move(conn, cid, "cleaned")  # dropped is final
    row = conn.execute("SELECT stage, reason FROM companies WHERE id = ?", (cid,)).fetchone()
    assert (row["stage"], row["reason"]) == ("dropped", "training institute")


def test_legal_moves_and_hold_reason(conn):
    cid = db.add_company(conn, "Acme", "acme.ai", "manual")
    db.move(conn, cid, "cleaned", code_score=4)
    db.move(conn, cid, "read")
    db.hold(conn, cid, "no sentence says what they do")
    row = conn.execute("SELECT * FROM companies WHERE id = ?", (cid,)).fetchone()
    assert (row["stage"], row["code_score"]) == ("held", 4)
    assert row["reason"] == "no sentence says what they do"


def test_unknown_field_name_refused(conn):
    cid = db.add_company(conn, "Acme", "acme.ai", "manual")
    with pytest.raises(ValueError, match="unknown"):
        db.move(conn, cid, "cleaned", **{"stage = 'done'; --": 1})


def test_stopped_run_does_not_redo_finished_rows(conn):
    ids = [db.add_company(conn, f"C{i}", f"c{i}.ai", "manual") for i in range(5)]
    done = []

    def work(row):
        if len(done) == 2:
            raise KeyboardInterrupt  # Ctrl+C in the middle of the run
        done.append(row["id"])
        return {"code_score": 3}

    with pytest.raises(KeyboardInterrupt):
        db.run_step(conn, "new", "cleaned", work)
    assert done == ids[:2]

    def work_again(row):
        done.append(row["id"])
        return {"code_score": 3}

    db.run_step(conn, "new", "cleaned", work_again)  # rerun
    assert sorted(done) == ids  # each row exactly once
    assert len(db.rows_at_stage(conn, "cleaned")) == 5


def test_drop_and_hold_inside_run_step(conn):
    ids = [db.add_company(conn, f"C{i}", f"c{i}.ai", "manual") for i in range(3)]

    def work(row):
        if row["id"] == ids[0]:
            raise db.Drop("training institute")
        if row["id"] == ids[1]:
            raise db.Hold("city unknown")
        return {"code_score": 2}

    assert db.run_step(conn, "new", "cleaned", work) == {"moved": 1, "dropped": 1, "held": 1}
    stages = [tuple(r) for r in conn.execute("SELECT stage, reason FROM companies ORDER BY id")]
    assert stages == [("dropped", "training institute"), ("held", "city unknown"),
                      ("cleaned", None)]


def test_release_only_from_held(conn):
    cid = db.add_company(conn, "Acme", "acme.ai", "manual")
    with pytest.raises(ValueError, match="only held"):
        db.release(conn, cid, "new", "check")  # still new
    db.hold(conn, cid, "city unknown")
    with pytest.raises(ValueError, match="only to"):
        db.release(conn, cid, "written", "skip ahead")
    with pytest.raises(ValueError, match="note"):
        db.release(conn, cid, "new", "  ")
    db.release(conn, cid, "cleaned", "city is Chennai, checked by hand")
    row = conn.execute("SELECT stage, reason FROM companies WHERE id = ?", (cid,)).fetchone()
    assert row["stage"] == "cleaned" and "was: city unknown" in row["reason"]


def test_dropped_stays_final(conn):
    cid = db.add_company(conn, "Acme", "acme.ai", "manual")
    db.drop(conn, cid, "unpaid")
    with pytest.raises(ValueError, match="only held"):
        db.release(conn, cid, "new", "changed my mind")


def test_release_not_used_by_pipeline_steps():
    pkg = Path(db.__file__).parent
    callers = [p.name for p in pkg.glob("*.py")
               if p.name != "db.py" and re.search(r"\brelease\s*\(", p.read_text("utf-8"))]
    assert callers == []


def test_old_database_gets_later_columns(tmp_path):
    path = tmp_path / "old.db"
    c = sqlite3.connect(path)
    phase1 = re.sub(r",\s*import_json TEXT.*?(?=\n\);)", "", db.SCHEMA, count=1, flags=re.S)
    c.executescript(phase1)  # Phase 1 schema: none of the later columns
    cols = {r[1] for r in c.execute("PRAGMA table_info(companies)")}
    assert not cols & set(db._LATER_COLUMNS)
    c.close()
    c = db.connect(path)
    db.init_db(c)
    assert set(db._LATER_COLUMNS) <= {r[1] for r in c.execute("PRAGMA table_info(companies)")}
    db.init_db(c)  # third time is still fine


def test_old_mails_table_gets_phase6_columns_and_trigger(tmp_path):
    path = tmp_path / "old.db"
    c = sqlite3.connect(path)
    old = re.sub(r"\s*profile_version TEXT,\s*--[^\n]*\n\s*not_ready[^\n]*\n\s*tokens_json[^\n]*",
                 "", db.SCHEMA, count=1)
    assert "not_ready" not in old
    c.executescript(old)
    c.close()
    c = db.connect(path)
    db.init_db(c)
    assert set(db._LATER_MAIL_COLUMNS) <= {r[1] for r in c.execute("PRAGMA table_info(mails)")}
    cid = db.add_company(c, "A", "a.ai", "manual")
    with c:
        c.execute("INSERT INTO contacts (company_id, email, source_url, rank) "
                  "VALUES (?, 'x@a.ai', 'https://a.ai', 1)", (cid,))
        c.execute("INSERT INTO mails (contact_id, kind, subject, body, status, not_ready) "
                  "VALUES (1, 'first', 's', 'b', 'passed', 'resume link missing')")
    with pytest.raises(sqlite3.DatabaseError, match="not ready"):
        with c:
            c.execute("UPDATE mails SET status = 'approved'")
    db.init_db(c)


def test_error_holds_only_that_row(conn):
    a = db.add_company(conn, "A", "a.ai", "manual")
    b = db.add_company(conn, "B", "b.ai", "manual")

    def work(row):
        if row["id"] == a:
            raise RuntimeError("site down")
        return None

    db.run_step(conn, "new", "cleaned", work)
    held = db.rows_at_stage(conn, "held")
    assert [r["id"] for r in held] == [a] and "site down" in held[0]["reason"]
    assert [r["id"] for r in db.rows_at_stage(conn, "cleaned")] == [b]


def test_drop_kind_saved_and_reopen_only_score(conn):
    a = db.add_company(conn, "A", "a.ai", "manual")
    b = db.add_company(conn, "B", "b.ai", "manual")
    for cid in (a, b):
        for st in ("cleaned", "read"):
            db.move(conn, cid, st)
    db.drop(conn, a, "weak match", "score", score=3)
    db.drop(conn, b, "unpaid", "rule")
    row = conn.execute("SELECT * FROM companies WHERE id = ?", (a,)).fetchone()
    assert (row["decided_by"], row["score"]) == ("score", 3)
    db.reopen_for_rescore(conn, a, "resume changed")
    assert conn.execute("SELECT stage FROM companies WHERE id = ?", (a,)).fetchone()[0] == "read"
    with pytest.raises(ValueError):
        db.reopen_for_rescore(conn, b, "resume changed")  # rule drops are final


def test_a_terminal_command_waits_for_the_dashboard(tmp_path, monkeypatch, capsys):    # B16
    import importlib
    from outreach.config import Settings
    s = Settings(db_path=tmp_path / "t.db", log_path=tmp_path / "l")
    monkeypatch.setattr("outreach.config.load_settings", lambda *a: s)
    assert db.acquire_lock(tmp_path / "run.lock", datetime.now())
    for name in ("refresh", "scout", "write", "contact", "read", "clean", "find"):
        importlib.import_module(f"outreach.{name}").main()
        assert "another run is going" in capsys.readouterr().out, name
    assert not (tmp_path / "t.db").exists()
    db.unlock(tmp_path / "run.lock")
    seen = []
    db.alone(lambda argv=None: seen.append((tmp_path / "run.lock").exists()))()
    assert seen == [True] and not (tmp_path / "run.lock").exists()
