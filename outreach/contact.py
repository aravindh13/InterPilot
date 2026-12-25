"""Contacts: scouted -> has_contact or held. No AI. SYSTEM_DESIGN.md 3.13.

    python -m outreach.contact --limit N
    python -m outreach.contact add COMPANY_ID --email E --source URL [--name N] [--role R]
    python -m outreach.contact list

Emails come only from the company's own pages (mailto links and visible text), read again
through the same polite Fetcher as read.py. An email is never guessed and a hidden one
("name [at] company") is never decoded. The email domain must be the company's domain and
must have an MX record. Skrapp (paid) is optional and off without a key. Page text and
names are untrusted data: nothing written on a page is followed.
"""

import argparse
import csv
import json
import re
import sqlite3
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote_plus, unquote, urlsplit

from outreach import check, db, read
from outreach.clean import Rules, make_rules
from outreach.db import Hold, Stop
from outreach.find import norm_name, site_key
from outreach.read import FetchError
from outreach.strategy import Strategy, valid_field

BLOCKED_LOCAL = {"noreply", "no-reply", "donotreply", "do-not-reply", "privacy", "legal",
                 "grievance", "support", "security", "abuse", "press", "billing",
                 "postmaster", "mailer-daemon"}
CAREERS_LOCAL = {"careers", "career", "jobs", "job", "hr", "hiring", "recruit", "recruiting",
                 "recruitment", "talent"}
GENERAL_LOCAL = {"hello", "contact", "contactus", "info"}
PERSONAL_DOMAINS = {"gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.in", "outlook.com",
                    "hotmail.com", "live.com", "icloud.com", "me.com", "proton.me",
                    "protonmail.com", "rediffmail.com", "aol.com", "zohomail.in",
                    "zohomail.com", "gmx.com", "yandex.com", "mail.com"}
MAX_EXTRA = 2
MAX_CONTACTS = 2
LINKEDIN = "https://www.linkedin.com/search/results/people/?keywords="  # a link to show only

_CONTACT_LINK = re.compile(r"contact|get[- ]in[- ]touch|reach[- ]us", re.I)
_TEAM_LINK = re.compile(r"\bteam\b|our[- ]team|people|leadership|founders?|meet[- ]the", re.I)
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_BAD_TLD = {"png", "jpg", "jpeg", "gif", "svg", "webp", "css", "js", "ico"}
_HIDDEN = [re.compile(r"[\w.+-]+\s*[\[({<]\s*at\s*[\])}>]\s*[\w-]+", re.I),
           re.compile(r"\b[\w.+-]+\s+at\s+[\w-]+\s+dot\s+[a-z]{2,}\b", re.I)]
_ROLE_WORDS = re.compile(r"\b(co-?founder|founder|ceo|cto|coo|chief|head|lead|director|vp|"
                         r"president|manager|recruiter|recruitment|hr|talent|engineer|"
                         r"scientist|owner|partner|proprietor|principal|designer|analyst|supervisor|"
                         r"architect|developer|coordinator)\b", re.I)
_SKIP_TAGS = {"script", "style", "template", "noscript", "svg"}
_BLOCK_TAGS = {"p", "div", "li", "br", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "td", "th",
               "section", "article", "footer", "header", "address", "ul", "ol", "table",
               "span"}


# ---------------------------------------------------------------- parsing one page

@dataclass
class Found:
    email: str
    url: str
    how: str                       # mailto | text
    name: str | None = None
    role: str | None = None
    line: int = -1


@dataclass
class Person:
    name: str
    role: str
    url: str


@dataclass
class Scan:
    found: list[Found] = field(default_factory=list)
    people: list[Person] = field(default_factory=list)
    hidden: bool = False
    links: list[tuple[str, str]] = field(default_factory=list)


class _Scanner(HTMLParser):
    """Visible lines (footer and nav included), links and mailto addresses. Never decodes."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lines: list[str] = []
        self.cur: list[str] = []
        self.skip = 0
        self.links: list[tuple[str, str]] = []
        self.mailto: list[tuple[str, str, int]] = []   # email, anchor text, line index
        self.hidden = False
        self._a: list | None = None

    def _flush(self):
        text = " ".join("".join(self.cur).split())
        if text:
            self.lines.append(text)
        self.cur = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if any(k == "data-cfemail" for k in a) or "/cdn-cgi/l/email-protection" in (
                a.get("href") or ""):
            self.hidden = True
        if tag in _SKIP_TAGS:
            self.skip += 1
        if tag in _BLOCK_TAGS:
            self._flush()
        if tag == "a" and a.get("href"):
            self._a = [a["href"].strip(), []]

    def handle_endtag(self, tag):
        if tag in _SKIP_TAGS and self.skip:
            self.skip -= 1
        if tag == "a" and self._a:
            href, parts = self._a
            label = " ".join("".join(parts).split())
            self.links.append((href, label))
            if href.lower().startswith("mailto:"):
                for e in unquote(href[7:].split("?")[0]).split(","):
                    self.mailto.append((e.strip(), label, len(self.lines)))
            self._a = None
        if tag in _BLOCK_TAGS:
            self._flush()

    def handle_data(self, data):
        if self.skip:
            return
        self.cur.append(data)
        if self._a is not None:
            self._a[1].append(data)

    def close(self):
        super().close()
        self._flush()


def _good_email(e: str) -> bool:
    return bool(_EMAIL.fullmatch(e)) and e.rsplit(".", 1)[-1].lower() not in _BAD_TLD


def _name_like(line: str) -> bool:
    """2 to 5 words like "Asha Rao", "S. Ramesh", "A. P. Kumar", "Zoë Müller", "O'Brien Lee":
    capital first letters, at least one full name, the rest may be initials. "Creative Director"
    and "Director Operations" are roles."""
    words = re.sub(r"\.(?=\S)", ". ", line).split()
    full = [w for w in words if len(w.strip(".")) > 1]
    return 2 <= len(words) <= 5 and len(line) <= 40 and bool(full) \
        and not any(_ROLE_WORDS.fullmatch(w) for w in (words[0], words[-1])) \
        and all(p[:1].isupper() and p.isalpha() and (len(p) == 1 or p[1:].islower())
                for w in words for p in re.split(r"['’-]", w.rstrip(".")))


def _role_line(line: str) -> bool:
    return len(line) <= 80 and "@" not in line and bool(_ROLE_WORDS.search(line))


def _local_matches(email: str, name: str) -> bool:
    local = re.sub(r"[^a-z]", "", email.split("@")[0].lower())
    plain = unicodedata.normalize("NFKD", check.without_title(name))    # Zoë -> Zoe
    parts = [re.sub(r"[^a-z]", "", p.lower()) for p in plain.split()]
    parts = [p for p in parts if p]
    if not parts:
        return False
    first, last = parts[0], parts[-1]
    return any(len(p) >= 3 and p in local for p in parts) \
        or (len(parts) > 1 and local == first[0] + last)


def link_person(lines: list[str], i: int, email: str,
                anchor: str = "") -> tuple[str | None, str | None]:
    """Name and role for an email, only when the page clearly ties them together: one name
    line and one role line next to it, no other email close by, and the person's name in
    the address. A miss only means an empty name ("Hi [Company] team").
    ponytail: layout heuristic; a person can fix a contact with `contact add`."""
    window = [j for j in range(max(0, i - 2), min(len(lines), i + 2)) if j != i]
    near = lines[max(0, i - 2):i + 3]
    if any(m.lower().strip(".") != email for x in near for m in _EMAIL.findall(x)):
        return None, None          # another email close by: the card is not clear
    names = [lines[j] for j in window if _name_like(lines[j])]
    roles = [lines[j] for j in window if _role_line(lines[j])]
    if anchor and _name_like(anchor):
        names = [anchor]
    if len(names) != 1 or len(roles) > 1:
        return None, None
    if not _local_matches(email, names[0]):
        return None, None
    return names[0], (roles[0] if roles else None)


def scan_html(html: str, url: str) -> Scan:
    sc = _Scanner()
    try:
        sc.feed(html)
        sc.close()
    except Exception:  # broken HTML: keep what was parsed
        pass
    out = Scan(hidden=sc.hidden, links=sc.links)
    seen: set[str] = set()
    for email, label, idx in sc.mailto:
        e = email.lower().strip(".")
        if not _good_email(e) or e in seen:
            continue
        seen.add(e)
        name, role = link_person(sc.lines, idx, e, label)
        out.found.append(Found(e, url, "mailto", name, role, idx))
    for i, line in enumerate(sc.lines):
        for m in _EMAIL.findall(line):
            e = m.lower().strip(".")
            if not _good_email(e) or e in seen:
                continue
            seen.add(e)
            name, role = link_person(sc.lines, i, e)
            out.found.append(Found(e, url, "text", name, role, i))
        if any(rx.search(line) for rx in _HIDDEN):
            out.hidden = True        # seen, never decoded
    for i in range(len(sc.lines) - 1):
        a, b = sc.lines[i], sc.lines[i + 1]
        near = " ".join(sc.lines[max(0, i - 1):i + 3])
        if _name_like(a) and _role_line(b) and not _EMAIL.search(near):
            out.people.append(Person(a, b, url))
    return out


# ---------------------------------------------------------------- choosing

def _tokens(text: str) -> set[str]:
    t = text.lower().replace("co-founder", "founder").replace("cofounder", "founder")
    t = t.replace("chief technology officer", "cto").replace("chief executive officer", "ceo")
    toks = set(re.findall(r"[a-z]+", t))
    if toks & {"head", "director", "vp", "principal", "chief", "manager"}:
        toks.add("lead")
    if toks & {"ceo", "owner", "proprietor"} or {"managing", "partner"} <= toks:
        toks.add("founder")
    if toks & {"designer", "creative"}:
        toks.add("design")
    if "engineer" in toks:
        toks.add("engineering")
    return toks


def role_fits(role: str | None, contact_roles: list[str], team_size: int | None) -> int | None:
    """Sort key (smaller = better) if the person's role fits the field, else None.
    CONTEXT.md: under 50 founder or CTO; 50-200 the field's lead; over 200 a recruiter."""
    if not role:
        return None
    have = _tokens(role)
    recruiter = bool(have & {"recruiter", "recruitment", "talent", "hr", "human"})
    best = None
    for k, wanted in enumerate(contact_roles):
        need = _tokens(wanted) - {"of", "the", "head"}
        if need & {"ceo", "owner", "proprietor"} or {"managing", "partner"} <= need:
            need = {"founder"}          # every word for the owner means the owner
        if need and need <= have:
            best = k if best is None else min(best, k)
    if best is None and not (recruiter and team_size is not None and team_size > 200):
        return None
    if best is None:
        best = 99
    if team_size is None:
        tier = 0
    elif team_size < 50:
        tier = 0 if have & {"founder", "cto", "ceo"} else 1
    elif team_size <= 200:
        tier = 0 if "lead" in have else 1
    else:
        tier = 0 if recruiter else 1
    return tier * 100 + best


def _local_tokens(email: str) -> set[str]:
    local = email.split("@")[0].lower()
    return {local} | set(re.split(r"[._+-]+", local))


def choose(found: list[Found], contact_roles: list[str], team_size: int | None) -> list[Found]:
    """At most 2, best first: a linked person with a fitting role, then careers/jobs/hr,
    then hello/contact/info. Anything else (sales@, unlinked personal-looking addresses,
    people whose role does not fit) is not used."""
    ranked = []
    for f in found:
        toks = _local_tokens(f.email)
        key = role_fits(f.role, contact_roles, team_size) if f.name else None
        if key is not None:
            ranked.append((0, key, f))
        elif toks & CAREERS_LOCAL:
            ranked.append((1, 0, f))
        elif toks & GENERAL_LOCAL:
            ranked.append((2, 0, f))
    ranked.sort(key=lambda x: (x[0], x[1]))
    return [f for _, _, f in ranked[:MAX_CONTACTS]]


# ---------------------------------------------------------------- checks

@dataclass
class Ctx:
    strategy: Strategy
    rules: Rules
    contacted_emails: frozenset[str] = frozenset()


def email_problem(email: str, company_domain: str, ctx: Ctx) -> tuple[str, str] | None:
    """(reason, hold kind) if this email must not be used, else None."""
    e = email.lower().strip()
    if not _good_email(e):
        return "not a valid email address", "contact"
    local, domain = e.split("@")
    if domain in PERSONAL_DOMAINS:
        return "personal address", "contact"
    cd = (company_domain or "").lower().removeprefix("www.")
    if not cd or not (domain == cd or domain.endswith("." + cd)):
        return f"email domain {domain} is not the company domain", "contact"
    if _local_tokens(e) & BLOCKED_LOCAL:
        return f"{local}@ is not a person's address", "contact"
    if site_key(domain) in ctx.rules.block_domains or e in ctx.contacted_emails:
        return ("do not contact (profile.yaml)" if site_key(domain) in ctx.rules.block_domains
                else "already contacted (contacted.csv)"), "rule"
    if site_key(domain) in ctx.rules.contacted_domains:
        return "already contacted (contacted.csv)", "rule"
    return None


def used_elsewhere(conn: sqlite3.Connection, email: str, company_id: int) -> str | None:
    r = conn.execute("SELECT c.name FROM contacts k JOIN companies c ON c.id = k.company_id "
                     "WHERE k.email = ? AND k.company_id != ?", (email, company_id)).fetchone()
    return r["name"] if r else None


def company_problem(row, ctx: Ctx) -> str | None:
    r = ctx.rules
    if norm_name(row["name"]) in r.block_names or site_key(row["domain"]) in r.block_domains:
        return "do not contact (profile.yaml)"
    if norm_name(row["name"]) in r.contacted_names or site_key(row["domain"]) in \
            r.contacted_domains:
        return "already contacted (contacted.csv)"
    return None


# ---------------------------------------------------------------- network (injectable)

def real_mx(domain: str) -> list[str]:
    """MX hosts through DNS-over-HTTPS (no new package). Never touches their mail server.
    [] = the domain cannot receive mail. FetchError = could not find out."""
    import requests
    for url in ("https://cloudflare-dns.com/dns-query", "https://dns.google/resolve"):
        try:
            r = requests.get(url, params={"name": domain, "type": "MX"},
                             headers={"accept": "application/dns-json"}, timeout=10)
            data = r.json()
        except Exception:
            continue
        status = data.get("Status")
        if status == 3:
            return []
        if status == 0:
            hosts = [a["data"].split()[-1].rstrip(".") for a in data.get("Answer", [])
                     if a.get("type") == 15 and a.get("data")]
            return [h for h in hosts if h]
    raise FetchError("connection", "DNS over HTTPS")


class SkrappClient:
    """Skrapp email finder (optional, paid). The key is never printed or put in a message."""
    URL = "https://api.skrapp.io/api/v3/people/email"

    def __init__(self, key: str, max_calls: int, transport=None):
        import requests
        self._key, self.max_calls = key, max_calls
        self.calls = 0
        self.transport = transport or (lambda url, headers, params: requests.get(
            url, headers=headers, params=params, timeout=20))

    def can_call(self) -> bool:
        return self.calls < self.max_calls

    def find(self, full_name: str, domain: str) -> dict:
        self.calls += 1
        r = self.transport(self.URL, {"X-Access-Key": self._key},
                           {"fullName": full_name, "domain": domain})
        code = r.status_code
        if code == 200:
            body = r.json()
            return {"status": 200, "email": body.get("email"),
                    "quality": (body.get("quality") or {}).get("status")}
        if code == 404 and "KNF" not in (r.text or ""):
            return {"status": 404}
        if code in (403, 404):
            raise Stop(f"Skrapp refused the request (HTTP {code}): check the key and credits")
        return {"status": code, "retry": True}   # 408, 429, 5xx: not saved


# ---------------------------------------------------------------- per company

def _page_urls(conn: sqlite3.Connection, company_id: int) -> list[str]:
    return [r["url"] for r in conn.execute(
        "SELECT url FROM pages WHERE company_id = ? ORDER BY id", (company_id,))]


def _fetch(f: read.Fetcher, url: str, domain: str, online: Callable[[], bool],
           log: list[dict]) -> str | None:
    """HTML of one page, or None (and a note) if it may not or cannot be read."""
    try:
        resp = f.get(url, site=domain)
    except FetchError:
        if not online():
            raise Stop("internet down") from None
        log.append({"url": url, "status": "no answer"})
        return None
    except (read.Disallowed, read.NotNow, read.Refused, read.OffSite) as e:
        log.append({"url": url, "status": f"skipped: {type(e).__name__}"})
        return None
    ctype = resp.headers.get("content-type", "").lower()
    if resp.status >= 400 or (ctype and "html" not in ctype) or len(resp.body) > read.MAX_BYTES:
        log.append({"url": url, "status": f"not usable ({resp.status})"})
        return None
    log.append({"url": url, "status": resp.status})
    return read._decode(resp)


def _extra_links(scans: list[Scan], base_urls: list[str], domain: str) -> list[str]:
    """First contact-like and first team-like same-site link, never one already listed."""
    from urllib.parse import urldefrag, urljoin
    chosen: list[str] = []
    for rx in (_CONTACT_LINK, _TEAM_LINK):
        for sc, base in zip(scans, base_urls):
            hit = None
            for href, label in sc.links:
                url = urldefrag(urljoin(base, href.strip()))[0]
                if urlsplit(url).scheme not in ("http", "https") or site_key(url) != domain:
                    continue
                if url in base_urls or url in chosen:
                    continue
                # a long label is a headline ("Meet the winner ..."), not a menu link
                if rx.search(f"{urlsplit(url).path} {label if len(label) <= 25 else ''}"):
                    hit = url
                    break
            if hit:
                chosen.append(hit)
                break
    return chosen[:MAX_EXTRA]


def _write_contacts(conn, company_id: int, picks: list[dict]) -> None:
    with conn:
        for rank, p in enumerate(picks, 1):
            conn.execute(
                "INSERT INTO contacts (company_id, name, role, email, source_url, found_by, "
                "mx, rank) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (company_id, p["name"], p["role"], p["email"], p["url"], p["found_by"],
                 p["mx"], rank))


def _clip(text: str | None) -> str | None:
    return " ".join(text.split())[:80] if text else None


def _skrapp_pick(conn, row, people: list[Person], contact_roles, skrapp, domain) -> dict | None:
    if skrapp is None or (row["score"] or 0) < 8:
        return None
    cands = sorted(((role_fits(p.role, contact_roles, row["team_size"]), p) for p in people
                    if role_fits(p.role, contact_roles, row["team_size"]) is not None),
                   key=lambda x: x[0])
    if not cands:
        return None
    person = cands[0][1]
    cached = conn.execute("SELECT * FROM skrapp_lookups WHERE full_name = ? AND domain = ?",
                          (person.name.lower(), domain)).fetchone()
    if cached is None:
        if not skrapp.can_call():
            return None
        res = skrapp.find(person.name, domain)
        if res.get("retry"):
            return None
        with conn:
            conn.execute("INSERT OR IGNORE INTO skrapp_lookups (company_id, full_name, domain, "
                         "http_status, email, quality) VALUES (?, ?, ?, ?, ?, ?)",
                         (row["id"], person.name.lower(), domain, res["status"],
                          res.get("email"), res.get("quality")))
        email, quality = res.get("email"), res.get("quality")
    else:
        email, quality = cached["email"], cached["quality"]
    if not email or quality != "valid":
        return None
    return {"email": email.lower(), "url": person.url, "how": "skrapp", "name": person.name,
            "role": person.role}


def contact_company(row, conn: sqlite3.Connection, f: read.Fetcher, online: Callable[[], bool],
                    mx: Callable[[str], list[str]], ctx: Ctx,
                    skrapp: SkrappClient | None = None) -> dict:
    domain = row["domain"]
    problem = company_problem(row, ctx)
    if problem:
        raise Hold(problem, "rule")

    existing = conn.execute("SELECT email FROM contacts WHERE company_id = ?",
                            (row["id"],)).fetchall()
    if existing:  # a crash rerun, a rescored company, or a hand add: keep them, no network
        for r in existing:
            bad = email_problem(r["email"], domain, ctx)
            if bad and bad[1] == "rule":
                raise Hold(bad[0], "rule")
        return {}

    info = json.loads(row["scout_json"]) if row["scout_json"] else {}
    field_id = info.get("best_field")
    fields = {x.id: x for x in ctx.strategy.fields}
    roles = fields[field_id].contact_roles if valid_field(field_id, ctx.strategy) else []
    log: list[dict] = []

    urls = _page_urls(conn, row["id"])
    scans: list[Scan] = []
    bases: list[str] = []
    for url in urls:
        html = _fetch(f, url, domain, online, log)
        if html is not None:
            scans.append(scan_html(html, url))
            bases.append(url)
    for url in _extra_links(scans, bases, domain):
        html = _fetch(f, url, domain, online, log)
        if html is not None:
            scans.append(scan_html(html, url))
            bases.append(url)
    audit: dict = {"pages": log, "found": [], "hidden": [], "mx": {}}

    def hold(reason: str):
        raise Hold(reason, "contact", contact_json=json.dumps(audit))

    if not scans:
        hold("could not read any page for contacts")

    found: dict[str, Found] = {}
    for sc, base in zip(scans, bases):
        if sc.hidden:
            audit["hidden"].append(base)
        for fnd in sc.found:
            if fnd.email not in found:
                found[fnd.email] = fnd
    good, other = [], []
    for fnd in found.values():
        bad = email_problem(fnd.email, domain, ctx)
        entry = {"email": fnd.email, "url": fnd.url, "how": fnd.how,
                 "name": _clip(fnd.name), "role": _clip(fnd.role), "used": False}
        if bad:
            entry["why"] = bad[0]
            other.append((fnd, bad))
        else:
            good.append(fnd)
        audit["found"].append(entry)
    for _, bad in other:
        if bad[1] == "rule" and not good:
            hold_rule = bad[0]
            raise Hold(hold_rule, "rule", contact_json=json.dumps(audit))

    picks = [{"email": x.email, "url": x.url, "name": _clip(x.name), "role": _clip(x.role),
              "found_by": "site"} for x in choose(good, roles, row["team_size"])]
    if not picks:
        people = [p for sc in scans for p in sc.people]
        sk = _skrapp_pick(conn, row, people, roles, skrapp, domain)
        if sk and not email_problem(sk["email"], domain, ctx):
            picks = [{"email": sk["email"], "url": sk["url"], "name": _clip(sk["name"]),
                      "role": _clip(sk["role"]), "found_by": "skrapp"}]
            audit["skrapp"] = {"name": sk["name"], "email": sk["email"]}
    if not picks:
        if audit["hidden"]:
            hold("email hidden on page: check by hand")
        offdomain = [b for _, b in other if "not the company domain" in b[0]
                     or "personal" in b[0]]
        if offdomain:
            hold(f"email on page is not on the company domain: {offdomain[0][0]}: check by hand")
        if good or other:
            names = ", ".join(x.email for x in list(found.values())[:3])
            hold(f"no fitting email (found: {names})")
        hold("no email on site")

    for p in picks:
        elsewhere = used_elsewhere(conn, p["email"], row["id"])
        if elsewhere:
            hold(f"email {p['email']} already used for {elsewhere}")
    for p in picks:  # MX once per domain; their mail server is never contacted
        d = p["email"].split("@")[1]
        if d not in audit["mx"]:
            try:
                hosts = mx(d)
            except FetchError:
                if not online():
                    raise Stop("internet down") from None
                hold("MX check failed: try later")
            audit["mx"][d] = hosts[0] if hosts else "none"
            if not hosts:
                hold("domain cannot receive mail (no MX record)")
        p["mx"] = audit["mx"][d]
    for e in audit["found"]:
        e["used"] = any(p["email"] == e["email"] for p in picks)
    _write_contacts(conn, row["id"], picks)
    return {"contact_json": json.dumps(audit)}


def run(conn: sqlite3.Connection, ctx: Ctx, f: read.Fetcher | None = None,
        online: Callable[[], bool] = read.real_online,
        mx: Callable[[str], list[str]] = real_mx, skrapp: SkrappClient | None = None,
        limit: int | None = None, ids: set[int] | None = None) -> dict[str, int]:
    f = f or read.Fetcher()
    return db.run_step(conn, "scouted", "has_contact",
                       lambda row: contact_company(row, conn, f, online, mx, ctx, skrapp),
                       limit=limit, ids=ids)


# ---------------------------------------------------------------- by hand

def add_by_hand(conn: sqlite3.Connection, company_id: int, email: str, source: str, ctx: Ctx,
                mx: Callable[[str], list[str]] = real_mx,
                online: Callable[[], bool] = read.real_online, name: str | None = None,
                role: str | None = None) -> dict:
    """Same checks as a run. The source page is not fetched (it may be a job post)."""
    row = conn.execute("SELECT * FROM companies WHERE id = ?", (company_id,)).fetchone()
    if row is None:
        raise ValueError(f"no company with id {company_id}")
    if not (row["stage"] == "scouted" or (row["stage"] == "held"
                                          and row["decided_by"] == "contact")):
        raise ValueError(f"company {company_id} is {row['stage']}: only scouted or "
                         "held-for-a-contact companies can get a contact")
    if urlsplit(source).scheme not in ("http", "https") or not urlsplit(source).netloc:
        raise ValueError("the source must be an http or https link")
    problem = company_problem(row, ctx)
    email = email.lower().strip()
    bad = problem and (problem, "rule") or email_problem(email, row["domain"], ctx)
    if bad:
        raise ValueError(bad[0])
    elsewhere = used_elsewhere(conn, email, company_id)
    if elsewhere:
        raise ValueError(f"email {email} is already used for {elsewhere}")
    have = [r["rank"] for r in conn.execute("SELECT rank FROM contacts WHERE company_id = ?",
                                            (company_id,))]
    if len(have) >= MAX_CONTACTS:
        raise ValueError("this company already has 2 contacts")
    d = email.split("@")[1]
    try:
        hosts = mx(d)
    except FetchError:
        if not online():
            raise Stop("internet down") from None
        raise ValueError("MX check failed: try later") from None
    if not hosts:
        raise ValueError("domain cannot receive mail (no MX record)")
    rank = 1 if 1 not in have else 2
    cid = db.contact_by_hand(conn, company_id, {
        "name": _clip(name), "role": _clip(role), "email": email, "source_url": source,
        "found_by": "hand", "mx": hosts[0], "rank": rank})
    return {"contact_id": cid, "rank": rank, "mx": hosts[0]}


def missing(conn: sqlite3.Connection, strategy: Strategy) -> list[dict]:
    """Companies still needing a contact, for `contact list`. No network, never opens
    LinkedIn: the link is only shown for the user to open."""
    out = []
    rows = conn.execute("SELECT * FROM companies WHERE stage = 'scouted' OR (stage = 'held' "
                        "AND decided_by = 'contact') ORDER BY score DESC, id").fetchall()
    fields = {x.id: x for x in strategy.fields}
    for r in rows:
        info = json.loads(r["scout_json"]) if r["scout_json"] else {}
        fid = info.get("best_field")
        roles = fields[fid].contact_roles if fid in fields else []
        careers = next((u for u in _page_urls(conn, r["id"]) if read._kind(u) == "careers"),
                       None)
        out.append({"id": r["id"], "name": r["name"], "score": r["score"],
                    "reason": r["reason"] or "not checked yet", "careers": careers,
                    "roles": roles,
                    "linkedin": LINKEDIN + quote_plus(f"{r['name']} {roles[0] if roles else ''}"
                                                      .strip())})
    return out


# ---------------------------------------------------------------- command line

def load_ctx() -> Ctx:
    from outreach.config import ROOT, load_profile, load_settings
    from outreach.strategy import load_strategy

    settings = load_settings()
    profile_path, contacted_path = (ROOT / "private" / "profile.yaml",
                                    ROOT / "private" / "contacted.csv")
    for p in (profile_path, contacted_path):
        if not Path(p).exists():
            raise FileNotFoundError(f"{p} is missing; contact.py will not run without it")
    profile = load_profile(profile_path)
    strategy = load_strategy(ROOT / "private" / "strategy.yaml", profile)
    with open(contacted_path, encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    emails = frozenset(c.strip().lower() for r in rows for c in [r.get("contact") or ""]
                       if "@" in c)
    rules = make_rules(settings.region, profile.get("do_not_contact") or [], rows)
    return Ctx(strategy, rules, emails)


@db.alone
def main(argv: list[str] | None = None) -> None:
    from outreach.config import load_settings
    from outreach.log import log
    from outreach.strategy import StrategyError

    p = argparse.ArgumentParser(prog="python -m outreach.contact")
    p.add_argument("--limit", type=int, default=None, help="check at most N companies")
    p.add_argument("--estimate", action="store_true", help="show counts; no network")
    sub = p.add_subparsers(dest="cmd")
    a = sub.add_parser("add", help="add a contact by hand")
    a.add_argument("company_id", type=int)
    a.add_argument("--email", required=True)
    a.add_argument("--source", required=True)
    a.add_argument("--name")
    a.add_argument("--role")
    sub.add_parser("list", help="companies without a contact")
    args = p.parse_args(argv)

    settings = load_settings()
    try:
        ctx = load_ctx()
    except (StrategyError, FileNotFoundError) as e:
        print(f"stopped: {e}")
        return
    conn = db.connect(settings.db_path)
    db.init_db(conn)

    if args.cmd == "list":
        for r in missing(conn, ctx.strategy):
            print(f"#{r['id']} {r['name']}  score {r['score']}  reason: {r['reason']}\n"
                  f"   careers: {r['careers'] or '-'}\n   LinkedIn people search: "
                  f"{r['linkedin']}")
        return
    if args.cmd == "add":
        try:
            res = add_by_hand(conn, args.company_id, args.email, args.source, ctx,
                              name=args.name, role=args.role)
        except Stop as e:
            print(f"stopped: {e} (nothing changed)")
            return
        except ValueError as e:
            print(f"refused: {e}")
            return
        print(f"contact added as rank {res['rank']} (MX {res['mx']}); company is now has_contact")
        log("contact_add", path=settings.log_path, company_id=args.company_id,
            rank=res["rank"])
        return

    n = len(db.rows_at_stage(conn, "scouted"))
    key = settings.skrapp_api_key
    print(f"{n} companies at 'scouted'; Skrapp "
          f"{'on (max ' + str(settings.skrapp_max_per_run) + ' lookups)' if key else 'off'}")
    if args.estimate:
        return
    if not read.real_online():
        print("stopped: internet down (nothing changed)")
        return
    skrapp = SkrappClient(key.get_secret_value(), settings.skrapp_max_per_run) if key else None
    try:
        counts = run(conn, ctx, skrapp=skrapp, limit=args.limit)
    except Stop as e:
        print(f"stopped: {e} (the current company was not changed)")
        log("contact_stopped", path=settings.log_path, why=str(e))
        return
    print(f"has_contact {counts['moved']}, held {counts['held']}, dropped {counts['dropped']}"
          + (f"; Skrapp lookups {skrapp.calls}" if skrapp else ""))
    log("contact", path=settings.log_path, **counts)


if __name__ == "__main__":
    main()
