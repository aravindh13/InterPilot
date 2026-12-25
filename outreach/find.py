"""Import company lists into tracker.db as stage 'new'.

    python -m outreach.find --source outscraper|apify|maps|manual FILE

Column names were checked on 17 Dec 2026 against:
  outscraper  https://outscraper.com/google-maps-scraper/  (column list)
  apify       https://apify.com/compass/crawler-google-places/output-schema
  maps        gosom/google-maps-scraper gmaps/entry.go (JSON tags and CSV headers)
Outscraper 'site' and 'full_address' are NOT in its current list; they are kept only
as fallbacks for older exports.

Emails and phone numbers are never saved here: Phase 5 finds contacts with proof.
"""

import argparse
import csv
import json
import re
import sqlite3
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from outreach import db

# One mapping per source: common field -> keys to try, first with a value wins.
MAPPINGS: dict[str, dict[str, list[str]]] = {
    "outscraper": {
        "name": ["name"], "website": ["website", "site"], "city": ["city"],
        "address": ["address", "full_address"], "category": ["category"],
        "categories": ["subtypes"], "description": ["description"],
    },
    "apify": {
        "name": ["title"], "website": ["website"], "city": ["city"],
        "address": ["address"], "category": ["categoryName"],
        "categories": ["categories"], "description": ["description"],
    },
    "maps": {
        "name": ["title"], "website": ["web_site", "website"],
        "city": ["complete_address.city"], "address": ["address"],
        "category": ["category"], "categories": ["categories"],
        "description": ["description", "descriptions"],
    },
    "manual": {  # our own CSV
        "name": ["name"], "website": ["website"], "city": ["city"],
        "address": ["address"], "category": ["category"], "categories": ["categories"],
        "description": ["description"], "notes": ["notes"], "remote": ["remote"],
        "team_size": ["team_size"], "hiring": ["hiring"], "can_pay": ["can_pay"],
        "stipend": ["stipend"],
    },
}

# Never a company website.
BLOCKED_HOSTS = ("linkedin.com", "justdial.com", "facebook.com", "fb.com", "instagram.com",
                 "goo.gl", "g.page", "business.google.com")
# One host, many unrelated sites: the path tells them apart (number of path parts to keep).
PATH_HOSTS = {"sites.google.com": 2, ".wixsite.com": 1, ".github.io": 1}


@dataclass
class Counts:
    read: int = 0
    added: int = 0
    duplicate: int = 0
    bad: int = 0
    problems: list[str] = field(default_factory=list)

    def __str__(self) -> str:
        return (f"read {self.read}, added {self.added}, "
                f"duplicate {self.duplicate}, bad {self.bad}")


def _host_matches(host: str, suffix: str) -> bool:
    return host == suffix or host.endswith("." + suffix)


def site_key(url: str | None) -> str | None:
    """Dedupe key for a company website, or None if it is not a company's own site."""
    if not url or not str(url).strip():
        return None
    url = str(url).strip()
    if "://" not in url:
        url = "http://" + url
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower().removeprefix("www.")
    except ValueError:
        return None
    if "." not in host or not re.fullmatch(r"[a-z0-9.-]+", host):
        return None
    if any(_host_matches(host, b) for b in BLOCKED_HOSTS):
        return None
    if host.startswith("maps.google.") or (re.match(r"(.+\.)?google\.[a-z.]+$", host)
                                           and parts.path.startswith("/maps")):
        return None
    for shared, keep in PATH_HOSTS.items():
        if host == shared or (shared.startswith(".") and host.endswith(shared)):
            segs = [s for s in parts.path.lower().split("/") if s][:keep]
            return "/".join([host, *segs])
    return host


LEGAL_WORDS = {"pvt", "private", "ltd", "limited", "llp", "inc", "llc", "opc", "corp", "co",
               "plc", "pty", "gmbh", "bv", "srl", "sarl"}


def norm_name(name: str | None) -> str:
    """Whole-name compare key: 'Acme Systems Pvt. Ltd.' -> 'acme systems'."""
    text = unicodedata.normalize("NFKC", name or "").lower().replace("&", " and ")
    words = re.sub(r"[\W_]", " ", text).split()     # every alphabet: an empty key would pass the block list
    while words and words[-1] in LEGAL_WORDS:
        words.pop()
    return " ".join(words)


def _get(obj: dict, key: str):
    """Value for 'a' or nested 'a.b' (gosom CSV stores the object as a JSON string)."""
    head, _, rest = key.partition(".")
    value = obj.get(head)
    if rest:
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                return None
        return _get(value, rest) if isinstance(value, dict) else None
    return value


def _yes_no(v) -> int | None:
    s = str(v).strip().lower() if v is not None else ""
    if s in {"yes", "y", "true", "1"}:
        return 1
    if s in {"no", "n", "false", "0"}:
        return 0
    return None  # unknown stays NULL, never 0


def _team_size(v) -> int | None:
    s = str(v).strip() if v is not None else ""
    if s.isdigit():
        return int(s)
    m = re.fullmatch(r"(\d+)\s*(?:-|–|to)\s*(\d+)", s)
    if m:
        # ponytail: midpoint of a range like "11-50"; store low/high if the 5-100 rule needs it
        return (int(m[1]) + int(m[2])) // 2
    return None


def to_record(obj: dict, source: str) -> dict:
    """One source row -> common format. Raises ValueError for a bad row."""
    rec = {}
    for name, keys in MAPPINGS[source].items():
        for k in keys:
            v = _get(obj, k)
            if v not in (None, "", [], {}):
                rec[name] = v
                break
    if not str(rec.get("name", "")).strip():
        raise ValueError("no company name")
    rec["name"] = str(rec["name"]).strip()
    if isinstance(rec.get("categories"), str):
        rec["categories"] = [c.strip() for c in rec["categories"].split(",") if c.strip()]
    return rec


def _rows(path: Path) -> Iterator[tuple[str, object]]:
    """(label, row) pairs. row is an Exception for a line that cannot be read."""
    suffix = path.suffix.lower()
    with open(path, encoding="utf-8-sig", newline="") as f:
        if suffix == ".csv":
            reader = csv.DictReader(f)
            for row in reader:
                yield f"line {reader.line_num}", row
        elif suffix in {".jsonl", ".ndjson"}:
            for n, line in enumerate(f, 1):
                if line.strip():
                    try:
                        yield f"line {n}", json.loads(line)
                    except ValueError as e:
                        yield f"line {n}", ValueError(f"broken JSON: {e}")
        elif suffix == ".json":
            data = json.load(f)
            if isinstance(data, dict):
                data = [data]
            if data and all(isinstance(x, list) for x in data):  # Outscraper API: list of lists
                data = [item for group in data for item in group]
            for n, item in enumerate(data, 1):
                yield f"item {n}", item
        else:
            raise ValueError(f"unknown file type {suffix}: use .csv, .json or .jsonl")


def _is_duplicate(conn: sqlite3.Connection, domain: str | None, rec: dict) -> bool:
    if domain:
        return conn.execute("SELECT 1 FROM companies WHERE domain = ?", (domain,)).fetchone() \
            is not None
    # No website: same whole name in the same city counts as the same company.
    key, city = norm_name(rec["name"]), str(rec.get("city") or "").strip().lower()
    for r in conn.execute("SELECT name, city FROM companies WHERE domain IS NULL"):
        if norm_name(r["name"]) == key and str(r["city"] or "").strip().lower() == city:
            return True
    return False


def import_file(conn: sqlite3.Connection, source: str, path: Path | str) -> Counts:
    if source not in MAPPINGS:
        raise ValueError(f"source must be one of {sorted(MAPPINGS)}")
    counts = Counts()
    for label, obj in _rows(Path(path)):
        counts.read += 1
        try:
            if isinstance(obj, Exception):
                raise obj
            if not isinstance(obj, dict):
                raise ValueError("not an object")
            rec = to_record(obj, source)
        except ValueError as e:
            counts.bad += 1
            counts.problems.append(f"{label}: {e}")
            continue

        website = rec.get("website")
        domain = site_key(website)
        info = {k: rec[k] for k in ("address", "categories", "description", "notes", "stipend")
                if k in rec}
        if website and not domain:
            info["rejected_website"] = str(website)
            website = None
        if _is_duplicate(conn, domain, rec):
            counts.duplicate += 1
            continue
        can_pay = _yes_no(rec.get("can_pay"))
        if can_pay is None and str(rec.get("stipend", "")).strip().lower() == "paid":
            can_pay = 1
        try:
            db.add_company(
                conn, rec["name"], domain, source,
                website=str(website).strip() if website else None,
                city=str(rec["city"]).strip() if rec.get("city") else None,
                remote=_yes_no(rec.get("remote")) or 0,
                category=str(rec["category"]).strip() if rec.get("category") else None,
                team_size=_team_size(rec.get("team_size")),
                hiring=_yes_no(rec.get("hiring")),
                can_pay=can_pay,
                import_json=json.dumps(info, ensure_ascii=False) if info else None,
            )
        except sqlite3.IntegrityError as e:
            if "UNIQUE" not in str(e):
                raise
            counts.duplicate += 1
            continue
        counts.added += 1
    return counts


@db.alone
def main(argv: list[str] | None = None) -> None:
    from outreach.config import NOT_UTF8, load_settings
    from outreach.log import log

    p = argparse.ArgumentParser(prog="python -m outreach.find")
    p.add_argument("--source", required=True, choices=sorted(MAPPINGS))
    p.add_argument("file", type=Path)
    args = p.parse_args(argv)

    settings = load_settings()
    conn = db.connect(settings.db_path)
    db.init_db(conn)
    try:
        counts = import_file(conn, args.source, args.file)
    except UnicodeDecodeError:
        print(f"stopped: {NOT_UTF8.format(args.file.name)}")
        return
    except (ValueError, OSError, csv.Error) as e:
        print(f"stopped: {args.file.name} could not be read: {e}")
        return
    print(counts)
    for problem in counts.problems:
        print(f"  bad {problem}")
    log("find", path=settings.log_path, source=args.source, file=str(args.file),
        read=counts.read, added=counts.added, duplicate=counts.duplicate, bad=counts.bad)


if __name__ == "__main__":
    main()
