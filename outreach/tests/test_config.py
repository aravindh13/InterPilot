import pytest

from outreach.config import ROOT, ConfigError, load_profile, load_settings

FAKE_KEY = "sk-ant-FAKE-0123456789"


def _env(tmp_path, text):
    p = tmp_path / ".env"
    p.write_text(text, encoding="utf-8")
    return p


def test_missing_mode_is_dry_run(tmp_path):
    s = load_settings(_env(tmp_path, "REGION=Chennai\n"), environ={})
    assert s.mode == "dry-run"
    assert load_settings(_env(tmp_path, "MODE=\n"), environ={}).mode == "dry-run"


def test_no_env_file_at_all(tmp_path):
    s = load_settings(tmp_path / "missing.env", environ={})
    assert s.mode == "dry-run" and s.anthropic_api_key is None


def test_bad_mode_stops_with_clear_error(tmp_path):
    env = _env(tmp_path, f"MODE=yolo\nANTHROPIC_API_KEY={FAKE_KEY}\n")
    with pytest.raises(ConfigError) as e:
        load_settings(env, environ={})
    assert "MODE" in str(e.value)
    assert FAKE_KEY not in str(e.value)


def test_daily_limit_cap(tmp_path):
    with pytest.raises(ConfigError, match="DAILY_NEW_LIMIT"):
        load_settings(_env(tmp_path, "DAILY_NEW_LIMIT=100\n"), environ={})


def test_missing_keys_do_not_crash(tmp_path):
    s = load_settings(_env(tmp_path, "MODE=dry-run\nANTHROPIC_API_KEY=\n"), environ={})
    assert s.anthropic_api_key is None and s.skrapp_api_key is None


def test_key_value_never_shown(tmp_path, capsys):
    s = load_settings(_env(tmp_path, f"ANTHROPIC_API_KEY={FAKE_KEY}\n"), environ={})
    print(s)
    print(repr(s))
    assert FAKE_KEY not in capsys.readouterr().out
    assert FAKE_KEY not in str(s) and FAKE_KEY not in repr(s)
    assert s.anthropic_api_key.get_secret_value() == FAKE_KEY  # still usable by code


def test_real_env_overrides_file(tmp_path):
    s = load_settings(_env(tmp_path, "MODE=review\n"), environ={"MODE": "dry-run"})
    assert s.mode == "dry-run"


def test_relative_paths_start_from_project_root(tmp_path):
    s = load_settings(_env(tmp_path, "DB_PATH=out/x.db\nLOG_PATH=\n"), environ={})
    assert s.db_path == ROOT / "out" / "x.db"
    absolute = tmp_path / "abs.db"
    assert load_settings(_env(tmp_path, f"DB_PATH={absolute}\n"), environ={}).db_path == absolute


def test_region_comma_list(tmp_path):
    s = load_settings(_env(tmp_path, "REGION= chennai , bengaluru ,, Coimbatore\n"), environ={})
    assert s.region == ["chennai", "bengaluru", "Coimbatore"]
    with pytest.raises(ConfigError, match="REGION"):
        load_settings(_env(tmp_path, "REGION= , \n"), environ={})


def test_load_profile(tmp_path):
    p = tmp_path / "profile.yaml"
    p.write_text("name: Test\ntarget_roles: [A, B]\n", encoding="utf-8")
    assert load_profile(p)["target_roles"] == ["A", "B"]
