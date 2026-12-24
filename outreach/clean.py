"""Round 1 filter in code (CONTEXT.md "Filtering"): new -> cleaned, dropped or held.

    python -m outreach.clean

Dropped is final, so a rule drops only on clear proof. If unsure: keep, or hold for a person.
A dead website needs the network, so that check is in Phase 3 (read.py).
"""

import csv
import json
import re
import sqlite3
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from outreach import db
from outreach.db import Drop, Hold
from outreach.find import norm_name, site_key

CITY_ALIASES = {
    "bangalore": "bengaluru", "bengaluru urban": "bengaluru",
    "whitefield": "bengaluru", "electronic city": "bengaluru",
    "madras": "chennai", "siruseri": "chennai", "sholinganallur": "chennai",
    "perungudi": "chennai", "navalur": "chennai", "kelambakkam": "chennai",
    "guindy": "chennai", "ambattur": "chennai",
    "pondicherry": "puducherry", "pondy": "puducherry", "pondcherry": "puducherry",
    "kovai": "coimbatore", "comibatore": "coimbatore",
    "gurgaon": "gurugram", "bombay": "mumbai", "andheri": "mumbai", "powai": "mumbai",
    "new delhi": "delhi", "calcutta": "kolkata", "salt lake": "kolkata",
    "secunderabad": "hyderabad", "hitec city": "hyderabad", "hitech city": "hyderabad",
    "gachibowli": "hyderabad", "madhapur": "hyderabad", "cyberabad": "hyderabad",
    "poona": "pune", "pimpri chinchwad": "pune", "pimpri": "pune", "chinchwad": "pune",
    "hinjewadi": "pune", "hinjawadi": "pune", "kharadi": "pune",
    "koramangala": "bengaluru", "indiranagar": "bengaluru", "hsr layout": "bengaluru",
    "mysore": "mysuru", "mangalore": "mangaluru", "belgaum": "belagavi", "hubli": "hubballi",
    "cochin": "kochi", "ernakulam": "kochi", "trivandrum": "thiruvananthapuram",
    "calicut": "kozhikode", "trichur": "thrissur", "baroda": "vadodara", "vizag": "visakhapatnam",
    "trichy": "tiruchirappalli", "tiruchi": "tiruchirappalli", "tiruchirapalli": "tiruchirappalli",
    "tuticorin": "thoothukudi", "banaras": "varanasi", "benares": "varanasi",
    "allahabad": "prayagraj", "simla": "shimla", "greater noida": "noida",
    "nyc": "new york", "new york city": "new york", "münchen": "munich", "munchen": "munich",
    "köln": "cologne", "koln": "cologne", "wien": "vienna", "zürich": "zurich", "genève": "geneva",
    "milano": "milan", "roma": "rome", "praha": "prague", "lisboa": "lisbon", "warszawa": "warsaw",
}
# Words removed from an address part before it is compared to a city name.
_ADDRESS_NOISE = {"phase", "stage", "sector", "block", "post", "pin", "india"}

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
    remote: bool                    # keep remote companies outside the region
    block_names: frozenset[str]     # do_not_contact from profile.yaml, normalized whole names
    block_domains: frozenset[str]   # do_not_contact entries that are domains, as site_key()
    contacted_names: frozenset[str]
    contacted_domains: frozenset[str]
    never: tuple[str, ...] = ()     # never_mention from profile.yaml (send.py checks every text)


def norm_city(city: str | None) -> str:
    c = " ".join(re.sub(r"[.\-]", " ", unicodedata.normalize("NFC", str(city or "")).lower()).split())
    return CITY_ALIASES.get(c, c)


def address_city(address: str | None, region) -> str | None:
    """Region city named by a whole address part. 'Chennai - 600119' and
    'Electronic City Phase 1' count; 'Bangalore Road, Mumbai' does not."""
    for part in re.split(r",| - ", str(address or "")):
        part = re.sub(r"\b(?=[a-z]*\d)[a-z\d]{2,4}\b", " ", part.lower())      # postcode: EC1A 1BB
        words = re.sub(r"[\W\d_]", " ", part).split()
        city = norm_city(" ".join(w for w in words if w not in _ADDRESS_NOISE))
        if city in region:
            return city
    return None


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
               contacted_rows: list[dict], remote: bool = True, never=()) -> Rules:
    dnc_names, dnc_domains = _split(do_not_contact)
    c_names = {norm_name(r.get("company")) for r in contacted_rows if r.get("company")}
    c_domains = {k for r in contacted_rows if (k := site_key(r.get("domain")))}
    return Rules(
        region=frozenset(norm_city(c) for c in region), remote=remote,
        block_names=frozenset(dnc_names - {""}),
        block_domains=frozenset(dnc_domains),
        contacted_names=frozenset(c_names - {""}),
        contacted_domains=frozenset(c_domains), never=tuple(never),
    )


def load_rules(region: list[str], profile_path: Path, contacted_path: Path,
               remote: bool = True) -> Rules:
    """Both files are required: never filter without the do-not-contact list."""
    from outreach.check import never_list
    from outreach.config import ConfigError, load_profile

    if not region:
        raise ConfigError("no city set: add REGION=City1,City2 to .env first")
    for p in (profile_path, contacted_path):
        if not Path(p).exists():
            raise FileNotFoundError(f"{p} is missing; clean.py will not run without it")
    profile = load_profile(profile_path)
    with open(contacted_path, encoding="utf-8-sig", newline="") as f:
        contacted = list(csv.DictReader(f))
    return make_rules(region, profile.get("do_not_contact") or [], contacted, remote,
                      never_list(profile))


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


def _training_category(c) -> bool:
    return " ".join(str(c or "").lower().split()) in TRAINING_CATEGORIES


def round1(row, rules: Rules) -> dict:
    """Return fields to save, or raise Drop / Hold.

    Every drop rule runs before any hold rule, so a held company has passed all drops
    and a person's release to 'cleaned' cannot skip one."""
    info = json.loads(row["import_json"]) if row["import_json"] else {}
    name = norm_name(row["name"])
    domain = row["domain"]
    stipend = str(info.get("stipend", "")).strip().lower()
    remote = bool(row["remote"]) and rules.remote
    fields = {}

    # Region facts, used by a drop (outside) and a hold (unknown).
    city = norm_city(row["city"])
    if not city or city not in rules.region:
        from_address = address_city(info.get("address"), rules.region)
        if from_address:
            city = from_address
            fields["city"] = from_address.title()

    # ---- drops (final) ----
    if not domain:
        raise Drop("no website")
    if name in rules.block_names or domain in rules.block_domains:
        raise Drop("do not contact (profile.yaml)")
    if name in rules.contacted_names or domain in rules.contacted_domains:
        raise Drop("already contacted (contacted.csv)")
    if _training_category(row["category"]):
        raise Drop(f"training institute (category: {row['category']})")
    if TRAINING_NAME.search(row["name"].lower()):
        raise Drop("training institute (name)")
    if stipend in {"fee", "pay-to-intern", "pay to intern"}:
        raise Drop("pay-to-intern")
    if stipend in {"unpaid", "none", "no"}:
        raise Drop("unpaid")
    if city and city not in rules.region and not remote:
        raise Drop(f"outside region ({row['city']}), not remote")
    score = code_score(row["hiring"], row["can_pay"], row["team_size"])
    known = all(x is not None for x in (row["hiring"], row["can_pay"], row["team_size"]))
    if known and score == 0:
        raise Drop("code score 0: not hiring, cannot pay, team size outside 5-100")

    # ---- holds (a person checks, then may release) ----
    extra = next((c for c in info.get("categories", []) if _training_category(c)), None)
    if extra:
        raise Hold(f"extra category is training ({extra}): check")
    text = f"{info.get('description', '')} {info.get('notes', '')}"
    if phrase := _has_phrase(text, FEE_PHRASES):
        raise Hold(f"text says '{phrase}': check if pay-to-intern")
    if phrase := _has_phrase(text, UNPAID_PHRASES):
        raise Hold(f"text says '{phrase}': check if unpaid")
    if not city and not remote:
        raise Hold("city unknown")

    fields["code_score"] = score
    return fields


def run(conn: sqlite3.Connection, rules: Rules) -> dict[str, int]:
    return db.run_step(conn, "new", "cleaned", lambda row: round1(row, rules))


@db.alone
def main() -> None:
    from outreach.config import ROOT, ConfigError, load_settings
    from outreach.log import log

    settings = load_settings()
    try:
        rules = load_rules(settings.region, ROOT / "private" / "profile.yaml",
                           ROOT / "private" / "contacted.csv", settings.remote)
    except (ConfigError, FileNotFoundError) as e:
        print(f"stopped: {e}")
        return
    conn = db.connect(settings.db_path)
    db.init_db(conn)
    counts = run(conn, rules)
    print(f"cleaned {counts['moved']}, dropped {counts['dropped']}, held {counts['held']}")
    log("clean", path=settings.log_path, **counts)


if __name__ == "__main__":
    main()
