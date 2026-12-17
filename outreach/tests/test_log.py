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
