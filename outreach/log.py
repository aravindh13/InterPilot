"""One JSON line per action in out/log.jsonl. Secret-looking fields are masked."""

import json
from datetime import datetime, timezone
from pathlib import Path

from tzlocal import get_localzone

from outreach.config import ROOT

LOG_PATH = ROOT / "out" / "log.jsonl"
LOCAL = get_localzone()         # the time zone of this computer: windows, limits and logs use it


def local_text(utc: str) -> str:
    """SQLite's datetime('now') is UTC: the same moment on the clock of this computer."""
    t = datetime.fromisoformat(utc)
    return (t if t.tzinfo else t.replace(tzinfo=timezone.utc)).astimezone(LOCAL).strftime(
        "%Y-%m-%d %H:%M:%S")


# A field is secret if one of its "_" words is one of these: api_key, apify_token and
# auth_token are masked; input_tokens, output_tokens and keywords are not.
_SECRET_WORDS = {"key", "token", "secret", "password", "apikey"}


def _secret(name: str) -> bool:
    return any(w in _SECRET_WORDS for w in name.lower().replace("-", "_").split("_"))


def _mask(name: str, value):
    if _secret(name):
        return "***"
    if isinstance(value, dict):
        return {k: _mask(str(k), v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_mask(name, v) for v in value]
    return value


def log(action: str, path: Path | None = None, **fields) -> None:
    path = Path(path or LOG_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = {"ts": datetime.now(LOCAL).isoformat(timespec="seconds"), "action": action}
    entry.update({k: _mask(k, v) for k, v in fields.items()})
    # default=str: a Settings object or SecretStr prints as '**********', never the value
    line = json.dumps(entry, default=str, ensure_ascii=False)
    with open(path, "a", encoding="utf-8") as f:
        f.write(line + "\n")
