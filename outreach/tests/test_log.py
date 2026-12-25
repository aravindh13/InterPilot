import json

from outreach.config import load_settings
from outreach.log import log

FAKE_KEY = "sk-ant-FAKE-0123456789"


def test_one_json_line_per_action(tmp_path):
    path = tmp_path / "log.jsonl"
    log("imported", path=path, company="Acme", count=3)
    log("dropped", path=path, company="Beta", reason="unpaid")
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    first = json.loads(lines[0])
    assert first["action"] == "imported" and first["count"] == 3 and "ts" in first


def test_keys_never_in_log(tmp_path):
    env = tmp_path / ".env"
    env.write_text(f"ANTHROPIC_API_KEY={FAKE_KEY}\n", encoding="utf-8")
    settings = load_settings(env, environ={})
    path = tmp_path / "log.jsonl"
    log("start", path=path, settings=settings)
    log("start", path=path, api_key=FAKE_KEY, nested={"apify_token": FAKE_KEY})
    log("start", path=path, settings=settings.model_dump())
    assert FAKE_KEY not in path.read_text(encoding="utf-8")


def test_token_counts_shown_keys_masked(tmp_path):
    path = tmp_path / "log.jsonl"
    log("scout", path=path, input_tokens=1200, output_tokens=300, keywords=["ai"],
        auth_token=FAKE_KEY, nested={"anthropic_api_key": FAKE_KEY, "client_secret": FAKE_KEY})
    entry = json.loads(path.read_text(encoding="utf-8"))
    assert entry["input_tokens"] == 1200 and entry["output_tokens"] == 300
    assert entry["keywords"] == ["ai"]
    assert entry["auth_token"] == "***"
    assert FAKE_KEY not in path.read_text(encoding="utf-8")


def test_the_clock_is_the_users_time_zone(tmp_path):                                 # G10
    from datetime import datetime, timezone

    from outreach.config import LOCAL
    utc = datetime(2026, 12, 21, 20, 0, tzinfo=timezone.utc)
    try:
        for zone, text in (("Europe/Berlin", "2026-12-21T21:00:00+01:00"), ("Asia/Kolkata", "2026-12-22T01:30:00+05:30")):
            (tmp_path / ".env").write_text(f"TIME_ZONE={zone}\n", encoding="utf-8")
            load_settings(tmp_path / ".env", {})
            assert utc.astimezone(LOCAL).isoformat() == text        # at once, without a restart
            assert datetime.fromisoformat(text).astimezone(LOCAL) == utc
        assert load_settings(None, {}).time_zone == "Asia/Kolkata"
    finally:
        load_settings(None, {})


def test_secrets_inside_lists_are_masked(tmp_path):                                 # B29
    log("x", path=tmp_path / "l.jsonl", tries=[{"api_key": "S3CRET"}, {"n": [{"token": "S3CRET"}]}])
    text = (tmp_path / "l.jsonl").read_text(encoding="utf-8")
    assert "S3CRET" not in text and text.count("***") == 2
