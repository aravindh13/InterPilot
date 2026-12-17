"""One JSON line per action in out/log.jsonl. Secret-looking fields are masked."""

import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from outreach.config import ROOT

LOG_PATH = ROOT / "out" / "log.jsonl"
IST = ZoneInfo("Asia/Kolkata")
_SECRET_WORDS = ("key", "token", "secret", "password")


def _mask(name: str, value):
    if any(w in name.lower() for w in _SECRET_WORDS):
        return "***"
    if isinstance(value, dict):
        return {k: _mask(str(k), v) for k, v in value.items()}
    return value


def log(action: str, path: Path | None = None, **fields) -> None:
    path = Path(path or LOG_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = {"ts": datetime.now(IST).isoformat(timespec="seconds"), "action": action}
    entry.update({k: _mask(k, v) for k, v in fields.items()})
    # default=str: a Settings object or SecretStr prints as '**********', never the value
    line = json.dumps(entry, default=str, ensure_ascii=False)
    with open(path, "a", encoding="utf-8") as f:
        f.write(line + "\n")
