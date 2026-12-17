"""Round 1 filter in code (CONTEXT.md "Filtering"): new -> cleaned, dropped or held.

    python -m outreach.clean

Dropped is final, so a rule drops only on clear proof. If unsure: keep, or hold for a person.
A dead website needs the network, so that check is in Phase 3 (read.py).
"""

import csv
import json
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from outreach import db
from outreach.db import Drop, Hold
from outreach.find import norm_name, site_key

CITY_ALIASES = {
    "bangalore": "bengaluru", "bengaluru urban": "bengaluru",
    "madras": "chennai",
    "pondicherry": "puducherry", "pondy": "puducherry", "pondcherry": "puducherry",
    "kovai": "coimbatore", "comibatore": "coimbatore",
}

# Google Maps categories that mean a training or coaching business. Exact match only.
TRAINING_CATEGORIES = {
    "training centre", "training center", "training institute", "training school",
    "computer training school", "computer training institute", "software training institute",
    "coaching center", "coaching centre", "educational institution", "education centre",
    "education center", "tutoring service", "vocational school", "vocational training school",
}
# Name phrases that mean the same. The word "training" alone is never enough.
TRAINING_NAME = re.compile(r"\b(training (institute|centre|center)|coaching (centre|center))\b")

FEE_PHRASES = ("internship fee", "registration fee", "pay for internship")
UNPAID_PHRASES = ("unpaid internship", "no stipend")


@dataclass(frozen=True)
class Rules:
    region: frozenset[str]          # normalized city names
    block_names: frozenset[str]     # do_not_contact from profile.yaml, normalized whole names
    block_domains: frozenset[str]   # do_not_contact entries that are domains, as site_key()
    contacted_names: frozenset[str]
    contacted_domains: frozenset[str]


def norm_city(city: str | None) -> str:
    c = " ".join(str(city or "").lower().replace(".", " ").split())
    return CITY_ALIASES.get(c, c)


def _split(entries) -> tuple[set[str], set[str]]:
    """Entries with a dot are domains, the rest are names."""
    names, domains = set(), set()
    for e in entries or []:
        e = str(e).strip()
        if not e:
            continue
        key = site_key(e) if "." in e else None
        if key:
            domains.add(key)
        else:
            names.add(norm_name(e))
    return names, domains


def make_rules(region: list[str], do_not_contact: list[str],
               contacted_rows: list[dict]) -> Rules:
    dnc_names, dnc_domains = _split(do_not_contact)
    c_names = {norm_name(r.get("company")) for r in contacted_rows if r.get("company")}
    c_domains = {k for r in contacted_rows if (k := site_key(r.get("domain")))}
    return Rules(
        region=frozenset(norm_city(c) for c in region),
        block_names=frozenset(dnc_names - {""}),
        block_domains=frozenset(dnc_domains),
        contacted_names=frozenset(c_names - {""}),
        contacted_domains=frozenset(c_domains),
    )


def load_rules(region: list[str], profile_path: Path, contacted_path: Path) -> Rules:
    """Both files are required: never filter without the do-not-contact list."""
    from outreach.config import load_profile

    for p in (profile_path, contacted_path):
        if not Path(p).exists():
            raise FileNotFoundError(f"{p} is missing; clean.py will not run without it")
    profile = load_profile(profile_path)
    with open(contacted_path, encoding="utf-8-sig", newline="") as f:
        contacted = list(csv.DictReader(f))
    return make_rules(region, profile.get("do_not_contact") or [], contacted)


def _has_phrase(text: str, phrases) -> str | None:
    t = " ".join(text.lower().split())
    return next((p for p in phrases if re.search(rf"\b{re.escape(p)}\b", t)), None)


def code_score(hiring, can_pay, team_size) -> int | None:
    """hiring 2, can pay 2, team of 5-100 1. Only known values count; all unknown = None."""
    known = [x for x in (hiring, can_pay, team_size) if x is not None]
    if not known:
        return None
    score = 0
    if hiring is not None:
        score += 2 * int(hiring)
    if can_pay is not None:
        score += 2 * int(can_pay)
    if team_size is not None:
        score += 1 if 5 <= team_size <= 100 else 0
    return score


def round1(row, rules: Rules) -> dict:
    """Return fields to save, or raise Drop / Hold. First rule that matches wins."""
    info = json.loads(row["import_json"]) if row["import_json"] else {}
    name = norm_name(row["name"])
    domain = row["domain"]

    # 1. no website
    if not domain:
        raise Drop("no website")
    # 2. own employers and their clients
    if name in rules.block_names or domain in rules.block_domains:
        raise Drop("do not contact (profile.yaml)")
    # 3. already contacted
    if name in rules.contacted_names or domain in rules.contacted_domains:
        raise Drop("already contacted (contacted.csv)")
    # 4. training institute: a Maps category or a clear name phrase, never one word
    cats = [row["category"] or "", *info.get("categories", [])]
    cat_hit = next((c for c in cats if " ".join(str(c).lower().split()) in TRAINING_CATEGORIES),
                   None)
    if cat_hit:
        raise Drop(f"training institute (category: {cat_hit})")
    if TRAINING_NAME.search(row["name"].lower()):
        raise Drop("training institute (name)")
    # 5-6. pay: our own stipend column is proof; free text only holds for a person to check
    stipend = str(info.get("stipend", "")).strip().lower()
    if stipend in {"fee", "pay-to-intern", "pay to intern"}:
        raise Drop("pay-to-intern")
    if stipend in {"unpaid", "none", "no"}:
        raise Drop("unpaid")
    text = f"{info.get('description', '')} {info.get('notes', '')}"
    if phrase := _has_phrase(text, FEE_PHRASES):
        raise Hold(f"text says '{phrase}': check if pay-to-intern")
    if phrase := _has_phrase(text, UNPAID_PHRASES):
        raise Hold(f"text says '{phrase}': check if unpaid")
    # 7. region
    fields = {}
    city = norm_city(row["city"])
    remote = bool(row["remote"])
    if not city:
        address = " ".join(str(info.get("address", "")).lower().split())
        found = next((c for c in rules.region if re.search(rf"\b{re.escape(c)}\b", address)),
                     None)
        if found is None:
            found = next((alias_to for alias, alias_to in CITY_ALIASES.items()
                          if alias_to in rules.region
                          and re.search(rf"\b{re.escape(alias)}\b", address)), None)
        if found:
            city = found
            fields["city"] = found.title()
        elif not remote:
            raise Hold("city unknown")
    if city and city not in rules.region and not remote:
        raise Drop(f"outside region ({row['city']}), not remote")
    # 8. code score
    score = code_score(row["hiring"], row["can_pay"], row["team_size"])
    known = all(x is not None for x in (row["hiring"], row["can_pay"], row["team_size"]))
    if known and score == 0:
        raise Drop("code score 0: not hiring, cannot pay, team size outside 5-100")
    fields["code_score"] = score
    return fields


def run(conn: sqlite3.Connection, rules: Rules) -> dict[str, int]:
    return db.run_step(conn, "new", "cleaned", lambda row: round1(row, rules))


def main() -> None:
    from outreach.config import ROOT, load_settings
    from outreach.log import log

    settings = load_settings()
    rules = load_rules(settings.region, ROOT / "private" / "profile.yaml",
                       ROOT / "private" / "contacted.csv")
    conn = db.connect(settings.db_path)
    db.init_db(conn)
    counts = run(conn, rules)
    print(f"cleaned {counts['moved']}, dropped {counts['dropped']}, held {counts['held']}")
    log("clean", path=settings.log_path, **counts)


if __name__ == "__main__":
    main()
