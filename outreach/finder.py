"""The "Find companies" button: tools/gmaps.exe with your search words and cities.

One slow browser, few scrolls, at most MAX_SEARCHES searches, once a day. The day is written down
before the start, so a failed run counts too. If Google shows a block (captcha, "unusual traffic",
429) the run stops and waits for tomorrow. The result is a file in private/searches/; "Start my
day" imports it. Automated searches may be against Google's terms: the page says so.

ponytail: the block signs are a best guess. No real block has been seen yet; add its text to
BLOCKED when one is.
"""

import json
import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from outreach.day import SEARCHES

MAX_SEARCHES = 8
DEPTH = 2                       # scrolls per search
TIMEOUT = 20 * 60               # seconds, for the whole run
BLOCKED = re.compile(r"captcha|unusual traffic|too many requests|google\.com/sorry|"
                     r"(?:status|code|http)\W{0,6}429", re.I)


class Refused(Exception):
    """The search does not start. The text says why."""


def _state(out: Path) -> dict:
    try:
        return json.loads((out / "finder.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def queries(strategy, cities: list[str], start: int = 0) -> tuple[list[str], int]:
    """Today's searches and where tomorrow starts. Every word in every city, a few a day."""
    words = list(dict.fromkeys(w.strip() for f in strategy.fields for w in f.search_words))
    every = [f"{w} in {c}" for w in words for c in cities]
    if not every:
        return [], 0
    n = min(MAX_SEARCHES, len(every))
    return [every[(start + i) % len(every)] for i in range(n)], (start + n) % len(every)


def problem(out: Path, exe: Path, cities: list[str], now: datetime) -> str | None:
    """Why the button cannot be used now, or None."""
    if not exe.exists():
        return "tools/gmaps.exe is missing: the README says where to get it"
    if not cities:
        return "choose your cities first (Settings, Targets)"
    st = _state(out)
    if st.get("day") == f"{now:%Y-%m-%d}":
        return f"already used today ({st.get('result') or 'it did not finish'}). Next: tomorrow"
    return None


def _kill(p) -> None:
    """The program we started and the browser it opened, nothing else."""
    if p.poll() is not None:
        return
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True)
    else:
        p.kill()


def find(root: Path, out: Path, strategy, cities: list[str], now: datetime,
         should_stop: Callable[[], str | None] = lambda: None,
         progress: Callable[[int], None] = lambda n: None,
         popen: Callable | None = None, wait: float = 1.0,
         clock: Callable[[], float] = time.monotonic) -> str:
    """Runs the searches and returns one line about the result. Raises Refused before the start."""
    root, out = Path(root), Path(out)
    exe = root / "tools" / "gmaps.exe"
    if why := problem(out, exe, cities, now):
        raise Refused(why)
    if why := should_stop():
        raise Refused(why)
    todo, after = queries(strategy, cities, int(_state(out).get("next") or 0))
    if not todo:
        raise Refused("no search words in your target fields")
    work = out / "finder"
    work.mkdir(parents=True, exist_ok=True)
    results = work / "results.jsonl"
    results.unlink(missing_ok=True)
    (work / "queries.txt").write_text("\n".join(todo) + "\n", encoding="utf-8")

    def save(result: str | None) -> None:
        (out / "finder.json").write_text(json.dumps(
            {"day": f"{now:%Y-%m-%d}", "next": after, "result": result}), encoding="utf-8")
    save(None)                                          # today is used, whatever happens next

    p = (popen or subprocess.Popen)([str(exe), "-input", str(work / "queries.txt"), "-results", str(results), "-json",
               "-depth", str(DEPTH), "-c", "1", "-lang", "en", "-exit-on-inactivity", "3m"],
              cwd=work, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
              text=True, encoding="utf-8", errors="replace",
              env={**os.environ, "DISABLE_TELEMETRY": "1"},
              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    blocked = threading.Event()

    def listen() -> None:
        with open(work / "run.log", "w", encoding="utf-8") as log:
            for line in p.stdout:
                log.write(line)
                if BLOCKED.search(line):
                    blocked.set()
    reader = threading.Thread(target=listen, daemon=True)
    reader.start()

    def places() -> int:
        return sum(1 for x in open(results, "rb")) if results.exists() else 0
    end, why = clock() + TIMEOUT, None
    try:
        while p.poll() is None:
            if blocked.is_set():
                why = "Google blocked the search, so it stopped. Try again tomorrow"
            elif stop := should_stop():
                why = f"stopped: {stop}"
            elif clock() > end:
                why = f"stopped after {TIMEOUT // 60} minutes"
            if why:
                break
            progress(places())
            time.sleep(wait)
    finally:
        _kill(p)                # also when something here fails: never leave a browser running
    reader.join(5)
    if why is None and blocked.is_set():
        why = "Google blocked the search, so it stopped. Try again tomorrow"
    if why is None and p.returncode:
        why = "the search program stopped with an error (out/finder/run.log)"
    n = places()
    if n:
        folder = root / SEARCHES
        folder.mkdir(parents=True, exist_ok=True)
        os.replace(results, folder / f"maps-{now:%Y%m%d-%H%M%S}.jsonl")
    text = f"{n} places found" + (f"; {why}" if why else "")
    save(text)
    return text + (". Press Start my day to read them." if n else ".")
