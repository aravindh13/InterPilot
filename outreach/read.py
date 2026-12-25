"""Read each cleaned company's own website: cleaned -> read, held or dropped.

    python -m outreach.read --limit N
    python -m outreach.read --repick      # pick sentences again from saved pages only

Home, about and careers only (max 3 pages), robots.txt before every URL, one request at a
time, 3-5 s between requests to a site, public pages only. Website text is DATA: nothing
written on a page is ever followed; only same-site about/careers links found by our own
rules are requested. A page that is empty until its JavaScript runs is opened once in the
Edge or Chrome of this computer (real_render), which can reach that one website and nothing else.
"""

import argparse
import ipaddress
import os
import random
import re
import shutil
import socket
import sqlite3
import subprocess
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urldefrag, urljoin, urlsplit
from urllib.robotparser import RobotFileParser

from outreach import db
from outreach.clean import code_score
from outreach.db import Drop, Hold, Stop
from outreach.find import norm_name, site_key
from outreach.schemas import clean

USER_AGENT = "InternPilot/0.1 (personal job-search research; reads public pages slowly)"
ROBOTS_AGENT = "InternPilot"
TIMEOUT = 15
MAX_BYTES = 5 * 1024 * 1024
MAX_REDIRECTS = 5
BACKOFF = (2, 4)            # 2 retries
GAP = (3.0, 5.0)            # seconds between requests to one site
CACHE_DAYS = 30
MAX_SENTENCES = 8


# ---------------------------------------------------------------- network parts

@dataclass
class Resp:
    status: int
    headers: dict[str, str]  # lower-case keys
    body: bytes
    url: str


class FetchError(Exception):
    """The site did not answer: kind is 'timeout' or 'connection'."""

    def __init__(self, kind: str, detail: str = ""):
        super().__init__(f"{kind}: {detail}" if detail else kind)
        self.kind = kind


class Refused(Exception):
    """We will not request this URL (scheme, private address, too many redirects)."""


class Disallowed(Exception):
    """robots.txt says no for this URL."""


class NotNow(Exception):
    """robots.txt could not be read (401/403/other 4xx/5xx/other site): do not read now."""


class OffSite(Exception):
    """A redirect leads to a different website."""


def real_transport(url: str, timeout: float) -> Resp:
    import requests

    try:
        r = requests.get(url, timeout=timeout, allow_redirects=False, stream=True,
                         headers={"User-Agent": USER_AGENT,
                                  "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.1"})
        with r:
            body = b""
            for chunk in r.iter_content(65536):
                body += chunk
                if len(body) > MAX_BYTES:  # stop reading; the size check marks it not ok
                    break
            return Resp(r.status_code, {k.lower(): v for k, v in r.headers.items()}, body, url)
    except requests.Timeout as e:
        raise FetchError("timeout", type(e).__name__) from None
    except requests.RequestException as e:
        raise FetchError("connection", type(e).__name__) from None


def real_resolve(host: str) -> list[str]:
    try:
        return [info[4][0] for info in socket.getaddrinfo(host, None)]
    except (socket.gaierror, UnicodeError) as e:
        raise FetchError("connection", f"DNS {e}") from None


RENDER_SECONDS = 45
_BROWSERS = (r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe")


def find_browser() -> str | None:
    """Edge (part of Windows) or Chrome."""
    bases = [os.environ.get(k) for k in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")]
    return next((str(p) for b in _BROWSERS for base in bases
                 if base and (p := Path(base) / b).exists()), None)


def real_render(url: str, ips: list[str]) -> bytes | None:
    """The page after its own JavaScript ran, or None. An empty, throw-away browser profile (no
    logins, no cookies of the user), no images, our honest User-Agent. The browser can reach only
    this host at the address we already checked: every other name and address is "not found".
    The first look lasts 0.2 s of page time, too short to pass a "checking your browser" page:
    if the site shows one, it is given back as it is (held as captcha) and we stop there."""
    exe, host = find_browser(), (urlsplit(url).hostname or "").lower()
    if not exe or not ips or not re.fullmatch(r"[a-z0-9.-]+", host):
        return None
    ip = min(ips, key=lambda x: ":" in x)      # IPv4 first
    ip = f"[{ip}]" if ":" in ip else ip
    first = _dump(exe, url, host, ip, 200)
    if first is None or _CAPTCHA.search(first.decode("utf-8", "replace")):
        return first
    time.sleep(GAP[0])
    return _dump(exe, url, host, ip, 8000)


def _dump(exe: str, url: str, host: str, ip: str, page_ms: int) -> bytes | None:
    bare = host.removeprefix("www.")
    with tempfile.TemporaryDirectory(prefix="internpilot-", ignore_cleanup_errors=True) as tmp:
        out = Path(tmp) / "page.html"
        with open(out, "wb") as fh:
            p = subprocess.Popen(
                [exe, "--headless=new", "--disable-gpu", "--no-first-run", "--disable-extensions",
                 "--disable-background-networking", "--disable-sync", "--disable-component-update",
                 "--mute-audio", "--no-proxy-server", "--blink-settings=imagesEnabled=false",
                 f"--user-data-dir={Path(tmp) / 'profile'}", f"--user-agent={USER_AGENT}",
                 f"--host-resolver-rules=MAP {bare} {ip}, MAP www.{bare} {ip}, MAP * ~NOTFOUND",
                 f"--virtual-time-budget={page_ms}", "--dump-dom", url],
                stdout=fh, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            end = time.monotonic() + RENDER_SECONDS
            while time.monotonic() < end and p.poll() is None:
                time.sleep(0.3)
                if out.read_bytes()[-20:].rstrip().endswith(b"</html>"):
                    break              # it often writes the page and then never closes
        finally:
            if p.poll() is None:       # the browser we started, with its own child processes
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True,
                               timeout=20)
                p.kill()
                p.wait(10)
        html = out.read_bytes()
        for _ in range(20):            # Windows frees the profile files a moment after the stop
            shutil.rmtree(Path(tmp) / "profile", ignore_errors=True)
            if not (Path(tmp) / "profile").exists():
                break
            time.sleep(0.5)
    if not html or b"main-frame-error" in html:      # the browser's own "can't reach" page
        return None
    return re.sub(rb"data:[\w/+.;=-]+,[\w+/=%-]+", b"", html)     # pictures inside the page


def real_online() -> bool:
    """Is MY internet up? Plain TCP to two public resolvers, no DNS needed."""
    for addr in (("1.1.1.1", 443), ("8.8.8.8", 53)):
        try:
            socket.create_connection(addr, timeout=3).close()
            return True
        except OSError:
            pass
    return False


def _bad_ip(ip: str) -> bool:
    a = ipaddress.ip_address(ip.split("%")[0])
    return (a.is_private or a.is_loopback or a.is_link_local or a.is_reserved
            or a.is_multicast or a.is_unspecified)


class Fetcher:
    """One per run. Holds robots.txt answers and the last request time per site."""

    def __init__(self, transport: Callable = real_transport, resolve: Callable = real_resolve,
                 sleep: Callable = time.sleep, clock: Callable = time.monotonic,
                 rand: Callable = random.uniform, render: Callable | None = None):
        self.transport, self.resolve = transport, resolve
        # A fake transport (tests) never opens a real browser.
        self.render = render or (real_render if transport is real_transport else None)
        self.ips: dict[str, list[str]] = {}
        self.sleep, self.clock, self.rand = sleep, clock, rand
        self.robots: dict[str, RobotFileParser | None | str] = {}
        self.last: dict[str, float] = {}
        self.crawl_delay: dict[str, float] = {}

    def _check(self, url: str) -> str:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https"):
            raise Refused(f"not http or https ({parts.scheme or 'no scheme'})")
        host = (parts.hostname or "").lower()
        if not host or host == "localhost" or host.endswith(".localhost"):
            raise Refused("private network address (localhost)")
        # ponytail: DNS is resolved again when connecting (rebinding gap); pin the checked IP
        # in the transport if that ever matters.
        ips = self.resolve(host)
        if not ips or any(_bad_ip(ip) for ip in ips):
            raise Refused(f"private network address ({host})")
        self.ips[host] = ips
        return host

    def _wait(self, host: str) -> None:
        gap = max(self.rand(*GAP), self.crawl_delay.get(host, 0.0))
        if host in self.last:
            wait = self.last[host] + gap - self.clock()
            if wait > 0:
                self.sleep(wait)
        self.last[host] = self.clock()

    def _request(self, url: str, host: str) -> Resp:
        """One GET, no redirects, 2 retries with backoff on timeout/connection/5xx/429."""
        err: FetchError | None = None
        resp: Resp | None = None
        for attempt in range(len(BACKOFF) + 1):
            self._wait(host)
            try:
                resp = self.transport(url, TIMEOUT)
                if resp.status < 500 and resp.status != 429:
                    return resp
            except FetchError as e:
                err, resp = e, None
            if attempt < len(BACKOFF):
                self.sleep(BACKOFF[attempt])
        if resp is not None:
            return resp  # still 5xx/429: the caller marks the page not ok
        raise err

    def _follow(self, url: str, site: str | None, robots: bool) -> Resp:
        for _ in range(MAX_REDIRECTS + 1):
            host = self._check(url)
            if site is not None and site_key(url) != site:
                raise OffSite(url)
            if robots and not self.allowed(url):
                raise Disallowed(url)
            resp = self._request(url, host)
            location = resp.headers.get("location")
            if resp.status in (301, 302, 303, 307, 308) and location:
                url = urldefrag(urljoin(url, location))[0]
                continue
            resp.url = url
            return resp
        raise Refused("too many redirects")

    def allowed(self, url: str) -> bool:
        """robots.txt answer for this URL. Raises NotNow if robots.txt cannot be read."""
        parts = urlsplit(url)
        base = f"{parts.scheme}://{parts.netloc}"
        if base not in self.robots:
            self.robots[base] = self._load_robots(base)
        rp = self.robots[base]
        if isinstance(rp, str):
            raise NotNow(rp)
        return rp is None or rp.can_fetch(ROBOTS_AGENT, url)

    def _load_robots(self, base: str) -> RobotFileParser | None | str:
        # robots.txt belongs to the host, so no same-site check here (sites.google.com/view/x
        # has its robots.txt at sites.google.com). Scheme and private-address checks still run.
        resp = self._follow(base + "/robots.txt", None, robots=False)
        if resp.status in (404, 410):
            return None  # no robots.txt: everything allowed
        if not 200 <= resp.status < 300:
            return f"robots.txt unavailable (HTTP {resp.status})"
        rp = RobotFileParser()
        rp.parse(resp.body.decode("utf-8", "replace").splitlines())
        rp.modified()  # can_fetch() refuses everything until a read time is set
        delay = rp.crawl_delay(ROBOTS_AGENT)
        if delay:
            self.crawl_delay[(urlsplit(base).hostname or "").lower()] = float(delay)
        return rp

    def get(self, url: str, site: str | None) -> Resp:
        """Follow redirects by hand; scheme, address, same-site and robots.txt at every hop.
        A page that is empty without JavaScript is read once more in the browser."""
        resp = self._follow(url, site, robots=True)
        if self.render and _needs_browser(resp):
            host = (urlsplit(resp.url).hostname or "").lower()
            self._wait(host)
            try:
                html = self.render(resp.url, self.ips[host])
            except (OSError, subprocess.SubprocessError):
                html = None            # no browser help: the page stays as it came
            if html:
                resp.body = html
                resp.headers = {**resp.headers, "content-type": "text/html; charset=utf-8"}
        return resp


# ---------------------------------------------------------------- HTML to text

_SKIP_TAGS = {"script", "style", "noscript", "nav", "footer", "svg", "template", "iframe",
              "form", "button", "select"}
_SKIP_ATTR = re.compile(r"testimonial|review|cookie|consent|gdpr|menu|navbar", re.I)
_BLOCK_TAGS = {"p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "br", "section",
               "article", "tr", "header", "main", "ul", "ol", "blockquote"}
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
         "source", "track", "wbr"}


class _Parser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title, self.meta = "", ""
        self.links: list[tuple[str, str]] = []
        self.parts: list[str] = []
        self._stack: list[tuple[str, bool]] = []
        self._in_title = False
        self._a: list | None = None

    def _skipping(self) -> bool:
        return any(skip for _, skip in self._stack)

    def handle_starttag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        if tag == "meta" and a.get("name", "").lower() == "description":
            self.meta = " ".join(a.get("content", "").split())
        if tag == "title":
            self._in_title = True
        if tag == "a" and a.get("href"):
            self._a = [a["href"], ""]
        if tag in _BLOCK_TAGS:
            self.parts.append("\n")
        if tag not in _VOID:
            skip = tag in _SKIP_TAGS or bool(_SKIP_ATTR.search(f"{a.get('class', '')} "
                                                               f"{a.get('id', '')}"))
            self._stack.append((tag, skip))

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        if tag == "a" and self._a is not None:
            self.links.append((self._a[0], " ".join(self._a[1].split())))
            self._a = None
        if tag in _BLOCK_TAGS:
            self.parts.append("\n")
        for i in range(len(self._stack) - 1, -1, -1):  # tolerate unclosed tags
            if self._stack[i][0] == tag:
                del self._stack[i:]
                break

    def handle_data(self, data):
        if self._in_title:
            self.title += data
            return
        if self._a is not None:
            self._a[1] += data
        if not self._skipping():
            self.parts.append(data)

    def text(self) -> str:
        lines = (" ".join(line.split()) for line in "".join(self.parts).splitlines())
        return "\n".join(line for line in lines if line)


@dataclass
class Page:
    url: str
    kind: str                # home | about | careers
    ok: bool
    text: str | None
    problem: str | None = None
    links: list[tuple[str, str]] = field(default_factory=list)


_CAPTCHA = re.compile(r"verify(ing)? you are (a )?human|checking your browser|cf-challenge|"
                      r"just a moment\.\.\.|attention required|are you a robot|"
                      r"complete the security check", re.I)
_PARKED = re.compile(r"domain (is|may be) for sale|buy this domain|this domain is parked|"
                     r"parked (free|domain)|domain parking|sedoparking|afternic|hugedomains|"
                     r"dan\.com", re.I)


def _decode(resp: Resp) -> str:
    m = re.search(r"charset=([\w-]+)", resp.headers.get("content-type", ""), re.I)
    try:
        return resp.body.decode(m.group(1) if m else "utf-8", "replace")
    except LookupError:
        return resp.body.decode("utf-8", "replace")


def to_page(resp: Resp, kind: str) -> Page:
    """Check one response and turn it into stored text. Never acts on what the page says."""
    import trafilatura

    # Not HTML or too big: refuse before parsing (a big page takes seconds to parse).
    ctype = resp.headers.get("content-type", "").lower()
    if resp.status < 400 and ctype and "html" not in ctype:
        return Page(resp.url, kind, False, None, f"not HTML ({ctype.split(';')[0].strip()})")
    if resp.status < 400 and len(resp.body) > MAX_BYTES:
        return Page(resp.url, kind, False, None, "over 5 MB")

    html = _decode(resp)
    parser = _Parser()
    try:
        parser.feed(html)
        parser.close()
    except Exception:  # broken HTML: keep what was parsed
        pass
    title = " ".join(parser.title.split())
    visible = f"{title}\n{parser.text()}"
    words = len(visible.split())

    problem = None
    ctype = resp.headers.get("content-type", "").lower()
    if _CAPTCHA.search(visible) and (words < 150 or resp.status >= 400):
        problem = "captcha"
    elif _PARKED.search(visible) and words < 300:
        problem = "parked"
    elif resp.status >= 400:
        problem = f"error {resp.status}"
    elif ctype and "html" not in ctype:
        problem = f"not HTML ({ctype.split(';')[0].strip()})"
    elif len(resp.body) > MAX_BYTES:
        problem = "over 5 MB"
    if problem:
        return Page(resp.url, kind, False, None, problem, parser.links)

    body = None
    try:
        body = trafilatura.extract(html, include_comments=False, include_tables=False)
    except Exception:
        body = None
    if not body or len(body.split()) < 30:
        body = parser.text()
    if len(body.split()) < 100:
        return Page(resp.url, kind, False, None, "under 100 words", parser.links)
    text = "\n".join(x for x in (title, parser.meta, body) if x)
    return Page(resp.url, kind, True, text, None, parser.links)


def _needs_browser(resp: Resp) -> bool:
    """A normal answer with scripts and almost no text. Never a captcha or error page (we do not
    get around those), and never a page that hides its email address from programs."""
    body = resp.body.lower()
    return (resp.status == 200 and b"<script" in body and b"email-protection" not in body
            and b"__cf_email__" not in body and to_page(resp, "home").problem == "under 100 words")


# ---------------------------------------------------------------- sentences

_ABOUT = re.compile(r"about|company|who-we-are|who we are|our-story|our story", re.I)
# "join" alone is too wide ("Join early access", "Join the waitlist").
_CAREERS = re.compile(r"career|\bjobs?\b|join[- ](us|our[- ]team|the[- ]team)\b|hiring|"
                      r"work[- ]with[- ]us", re.I)
_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[\"“'(A-Z0-9])")
_SKIP_LINE = re.compile(r"cookie|privacy policy|terms of (use|service)|all rights reserved|©|"
                        r"testimonial|\breviews?\b|\breviewed\b|\brated\b|★|⭐|\bstars?\b|"
                        r"newsletter", re.I)
_INJECTION = re.compile(r"ignore (all |any |your |the |previous |prior |above |these )*"
                        r"(instructions|prompts?|rules)|disregard (all |any |previous )*"
                        r"instructions|system prompt|you are (now )?(an? )?(ai|assistant|"
                        r"language model|chatbot)|(give|award|assign) (this|the|our) "
                        r"(company|startup|site) \d+ points|score this (company|startup)",
                        re.I)
_ATTRIBUTION = re.compile(r"[—–]\s*[A-Z][\w.]+")
# "Says what the company does": a doing verb, or "is ... platform/company/tool".
# A bare "is a" is not enough ("Every day is a new chance" says nothing), but
# "is India's full-stack AI platform" is.
_DOES = re.compile(r"\b(we('ve| have)? (build|built|help|make|provide|offer|enable|develop|"
                   r"create|power|automate|design|manufactur|suppl(y|ied)|craft|research|"
                   r"analy[sz]e|test|train|repair|install|print|publish|deliver)(e?d|e)?|"
                   r"manufactures|supplies|crafts|researches|analy[sz]es|trains|installs|"
                   r"publishes|delivers|helps|builds|provides|offers|enables|"
                   r"develops|automates|powers|platform (for|that)|solutions? for|"
                   r"(is|are) [^.:]{0,60}?\b(platform|company|startup|tool|software|"
                   r"product|provider|solution|api|marketplace|engine|service)s?)\b",
                   re.I)
# Words that matter for any field. Field words (AI, vision, ML ...) come from
# private/strategy.yaml, so the picker follows the resume, not this file.
GENERAL_KEYWORDS = ("hiring", "internship", "internships", "intern", "interns", "funding",
                    "raised", "series a", "series b", "series c", "series d", "seed", "backed",
                    "customers", "founded", "startup", "product", "platform", "api", "saas",
                    "enterprise", "enterprises", "engineers", "engineer")


def keyword_pattern(words) -> re.Pattern:
    """General words plus the strategy's website_keywords, as one whole-word regex."""
    allw = {w.lower().strip() for w in (*GENERAL_KEYWORDS, *words)} - {""}
    alts = "|".join(re.escape(w).replace(r"\ ", r"\s+")
                    for w in sorted(allw, key=len, reverse=True))
    return re.compile(rf"\b({alts})\b", re.I)


@dataclass
class Sentence:
    text: str
    url: str
    score: float
    does: bool
    order: int


def _menu_like(s: str) -> bool:
    words = s.split()
    if len(words) < 5 or s.count("|") >= 2 or s.count("•") >= 2 or s.count("·") >= 2:
        return True
    caps = sum(w[:1].isupper() for w in words)
    return not s.rstrip().endswith((".", "!", "?")) and caps / len(words) >= 0.7


def pick_sentences(pages: list[Page], keywords: re.Pattern) -> list[Sentence]:
    """Exact copies, 30-300 characters, no repeats, best 8 by keyword score."""
    seen, found, order = set(), [], 0
    for page in pages:
        for line in page.text.splitlines():
            for s in _SPLIT.split(line.strip()):
                s = s.strip()
                order += 1
                if not 30 <= len(s) <= 300 or s not in page.text:
                    continue
                if (s[:1] in "\"“‘'" or _ATTRIBUTION.search(s) or _SKIP_LINE.search(s)
                        or _INJECTION.search(s) or _menu_like(s)):
                    continue
                key = clean(s)
                if key in seen:
                    continue
                seen.add(key)
                does = bool(_DOES.search(s))
                score = len({" ".join(m.lower().split()) for m in keywords.findall(s)}) + (3 if does else 0)
                if score > 0:
                    found.append(Sentence(s, page.url, float(score), does, order))
    best = sorted(found, key=lambda x: (-x.score, x.order))[:MAX_SENTENCES]
    return sorted(best, key=lambda x: x.order)


_GENERIC = {"ai", "labs", "lab", "systems", "system", "technologies", "technology", "tech",
            "solutions", "solution", "software", "india", "the", "and", "of", "global",
            "digital", "data", "analytics", "services", "infotech", "info", "innovations",
            "ventures", "studio", "studios", "works", "group", "consulting", "it", "private"}


def main_word(name: str) -> str | None:
    return next((w for w in norm_name(name).split() if w not in _GENERIC and len(w) >= 3), None)


def name_on_site(name: str, domain: str, pages: list[Page]) -> bool:
    word = main_word(name)
    if word is None:
        return True  # only generic words: nothing to check
    if word in domain:
        return True
    return any(re.search(rf"\b{re.escape(word)}\b", p.text.lower()) for p in pages)


_HIRING = re.compile(r"\b(internships?|interns?|open (roles|positions)|current openings|"
                     r"we'?re hiring|we are hiring|apply now)\b", re.I)
_NOT_HIRING = re.compile(r"\b(no (current |open )?(openings|positions|roles|vacancies)|"
                         r"not (currently )?hiring)\b", re.I)


def careers_hiring(text: str) -> bool:
    return bool(_HIRING.search(text)) and not _NOT_HIRING.search(text)


_CLIENTS = r"(our )?(major |key )?(clients|customers)\s*:\s*\w"        # "Clients: Harbor Mills, ..."
_PAY = re.compile(r"\b(raised|raises|raising|funding|funded|series [a-d]|seed round|"
                  r"pre-seed|backed by|investors?|our customers|customers include|"
                  r"clients include|paying customers|trusted by \d[\d,+]*|"
                  r"(supplied|supply|supplying|served|serve|serving) (to )?((over|more than|about) )?\d[\d,+]*|"
                  r"\d[\d,]*\+? (clients|customers|oems))\b|^" + _CLIENTS, re.I)
_SELF = re.compile(r"\b(we|our|(?-i:us|Us))\b|^" + _CLIENTS, re.I)     # "US" is the country


def pay_signal(name: str, pages: list[Page]) -> str | None:
    """The first sentence on the company's OWN pages saying it raised money or has
    customers, and that is about this company (its name or we/our/us).
    "OpenAI raised $6B" on a blog page does not count. None = unknown, never 0."""
    word = main_word(name)
    for page in pages:
        if not page.ok:
            continue
        for line in page.text.splitlines():
            for s in _SPLIT.split(line.strip()):
                s = s.strip()
                if not 20 <= len(s) <= 300 or not _PAY.search(s) or _INJECTION.search(s):
                    continue
                if s[:1] in "‘'" or re.search('["“]', s) or _ATTRIBUTION.search(s):
                    continue  # a customer quote is not the company speaking
                about_us = _SELF.search(s) or (word and re.search(rf"\b{re.escape(word)}\b",
                                                                   s.lower()))
                if about_us:
                    return s
    return None


# ---------------------------------------------------------------- per company

def _kind(url: str) -> str:
    path = urlsplit(url).path
    return "careers" if _CAREERS.search(path) else ("home" if path in ("", "/") else "about")


def cached_pages(conn: sqlite3.Connection, company_id: int,
                 max_days: int | None = CACHE_DAYS) -> list[Page] | None:
    """Saved pages of the last max_days days (None = all saved pages, any age)."""
    age = "" if max_days is None else f"AND read_at >= datetime('now', '-{int(max_days)} days') "
    rows = conn.execute(
        f"SELECT url, text, ok FROM pages WHERE company_id = ? {age}ORDER BY id",
        (company_id,)).fetchall()
    if not any(r["ok"] for r in rows):
        return None
    return [Page(r["url"], _kind(r["url"]), bool(r["ok"]), r["text"]) for r in rows]


def save_pages(conn: sqlite3.Connection, company_id: int, pages: list[Page]) -> None:
    with conn:  # one commit for all pages of a company
        for p in pages:
            conn.execute(
                # a page two companies share stays with the first one: its proof needs it
                "INSERT INTO pages (company_id, url, text, ok, read_at) "
                "VALUES (?, ?, ?, ?, datetime('now')) ON CONFLICT (url) DO UPDATE SET "
                "text = excluded.text, ok = excluded.ok, read_at = excluded.read_at "
                "WHERE pages.company_id = excluded.company_id",
                (company_id, p.url, p.text, int(p.ok)))


def save_sentences(conn: sqlite3.Connection, company_id: int, found: list[Sentence]) -> None:
    with conn:  # replace, so a rerun never doubles them
        conn.execute("DELETE FROM sentences WHERE company_id = ?", (company_id,))
        conn.executemany(
            "INSERT INTO sentences (company_id, url, text, score) VALUES (?, ?, ?, ?)",
            [(company_id, s.url, s.text, s.score) for s in found])


def _pick_links(home: Page, site: str) -> list[tuple[str, str]]:
    """(kind, url) for the first same-site careers and about links. Max 2."""
    chosen: dict[str, str] = {}
    for href, label in home.links:
        url = urldefrag(urljoin(home.url, href.strip()))[0]
        if urlsplit(url).scheme not in ("http", "https") or site_key(url) != site:
            continue  # other sites, mailto:, javascript: ... are never followed
        if url.rstrip("/") == home.url.rstrip("/") or url in chosen.values():
            continue
        where = f"{urlsplit(url).path} {label}"
        if "careers" not in chosen and _CAREERS.search(where):
            chosen["careers"] = url
        elif "about" not in chosen and _ABOUT.search(where):
            chosen["about"] = url
    return [(k, chosen[k]) for k in ("about", "careers") if k in chosen]


_OWN_NAME = re.compile(r"([\w-]{3,})\.(?:(?:co|com|net|org|ac)\.)?[a-z]{2,}")


def _moved_to(old: str, new: str | None) -> bool:
    """acme.in -> acme.ai: the site itself sends us to the same name with another ending."""
    a, b = _OWN_NAME.fullmatch(old), _OWN_NAME.fullmatch(new or "")
    return bool(a and b and a[1] == b[1])


def fetch_site(row, f: Fetcher, online: Callable[[], bool]) -> list[Page]:
    domain = row["domain"]
    resp, error = None, None
    urls = [f"https://{domain}/", f"http://{domain}/"]
    while urls:
        try:
            resp = f.get(urls.pop(0), site=domain)
            break
        except FetchError as e:
            error = e
            if e.kind != "connection":
                break
        except Disallowed:
            raise Hold("robots.txt disallows the home page") from None
        except NotNow as e:
            raise Hold(str(e)) from None
        except Refused as e:
            raise Hold(f"home page refused: {e}") from None
        except OffSite as e:
            if domain != row["domain"] or not _moved_to(domain, site_key(str(e))):
                raise Hold(f"home page redirects to {e}: check") from None
            domain, urls = site_key(str(e)), [str(e)]
    if resp is None:
        if not online():
            raise Stop("internet down")
        raise Hold(f"site not answering ({error.kind})")

    home = to_page(resp, "home")
    if home.problem == "parked":
        raise Drop("parked or for-sale domain")
    pages = [home]
    # Follow links only from a real home page (a short JS-heavy one is fine);
    # never from an error or captcha page.
    links = _pick_links(home, domain) if home.ok or home.problem == "under 100 words" else []
    for kind, url in links:
        try:
            pages.append(to_page(f.get(url, site=domain), kind))
        except FetchError:
            if not online():
                raise Stop("internet down") from None
        except (Disallowed, NotNow, Refused, OffSite):
            pass  # skip this page, keep the others
    return pages


def read_company(row, conn: sqlite3.Connection, f: Fetcher,
                 online: Callable[[], bool], keywords: re.Pattern) -> dict:
    pages = cached_pages(conn, row["id"])
    if pages is None:
        pages = fetch_site(row, f, online)
        save_pages(conn, row["id"], pages)
    ok = [p for p in pages if p.ok]
    if not ok:
        problems = "; ".join(f"{p.kind}: {p.problem}" for p in pages)
        raise Hold(f"no readable page ({problems})")

    domain, moved = site_key(ok[0].url) or row["domain"], {}
    if domain != row["domain"]:        # the company moved to a new domain: keep that one
        same = conn.execute("SELECT id FROM companies WHERE domain = ?", (domain,)).fetchone()
        if same:
            raise Drop(f"same website as company #{same['id']}")
        moved = {"domain": domain}

    found = pick_sentences(ok, keywords)
    save_sentences(conn, row["id"], found)
    if not name_on_site(row["name"], domain, ok):
        raise Hold("name not on website", **moved)
    if not any(s.does for s in found):
        raise Hold("review list", **moved)

    hiring = row["hiring"]  # never set to 0 here
    if any(p.kind == "careers" and careers_hiring(p.text) for p in ok):
        hiring = 1
    can_pay, why = row["can_pay"], row["can_pay_why"]  # never set to 0 here
    if can_pay is None and (why := pay_signal(row["name"], ok)):
        can_pay = 1
    return {**moved, "hiring": hiring, "can_pay": can_pay, "can_pay_why": why,
            "code_score": code_score(hiring, can_pay, row["team_size"])}


def run(conn: sqlite3.Connection, keywords: re.Pattern, f: Fetcher | None = None,
        online: Callable[[], bool] = real_online, limit: int | None = None) -> dict[str, int]:
    f = f or Fetcher()
    return db.run_step(conn, "cleaned", "read",
                       lambda row: read_company(row, conn, f, online, keywords), limit=limit)


# Held only because the website could not be read that day.
UNREAD = ("no readable page%", "site not answering%", "robots.txt unavailable%",
          "home page redirects%")


def unread_ids(conn: sqlite3.Connection) -> list[int]:
    where = " OR ".join(["reason LIKE ?"] * len(UNREAD))
    return [r["id"] for r in conn.execute(
        f"SELECT id FROM companies WHERE stage = 'held' AND ({where}) ORDER BY id", UNREAD)]


def repick(conn: sqlite3.Connection, keywords: re.Pattern) -> dict[str, int]:
    """Pick sentences again from saved pages after the strategy changed.

    No network, no stage change: "says what they do" does not depend on keywords,
    so a held "review list" company cannot become readable (or the other way).
    """
    rows = conn.execute("SELECT id FROM companies WHERE stage NOT IN ('dropped', 'done') "
                        "ORDER BY id").fetchall()
    n = 0
    for r in rows:
        pages = cached_pages(conn, r["id"], max_days=None)
        if pages is None:
            continue
        save_sentences(conn, r["id"], pick_sentences([p for p in pages if p.ok], keywords))
        n += 1
    return {"companies": n}


def load_keywords() -> re.Pattern:
    """Profile + strategy from private/; stops if either is missing or bad."""
    from outreach.config import ROOT, load_profile
    from outreach.strategy import StrategyError, keywords, load_strategy

    profile_path = ROOT / "private" / "profile.yaml"
    if not profile_path.exists():
        raise StrategyError(f"{profile_path} is missing; read.py will not run without it")
    strategy = load_strategy(ROOT / "private" / "strategy.yaml", load_profile(profile_path))
    return keyword_pattern(keywords(strategy))


@db.alone
def main(argv: list[str] | None = None) -> None:
    from outreach.config import load_settings
    from outreach.log import log

    p = argparse.ArgumentParser(prog="python -m outreach.read")
    p.add_argument("--limit", type=int, default=None, help="read at most N companies")
    p.add_argument("--repick", action="store_true",
                   help="pick sentences again from saved pages (no website visits)")
    args = p.parse_args(argv)

    from outreach.strategy import StrategyError
    try:
        kw = load_keywords()
    except StrategyError as e:
        print(f"stopped: {e}")
        return
    settings = load_settings()
    if args.repick:
        conn = db.connect(settings.db_path)
        db.init_db(conn)
        counts = repick(conn, kw)
        print(f"sentences picked again for {counts['companies']} companies (no website visits)")
        log("read_repick", path=settings.log_path, **counts)
        return
    if not real_online():
        print("stopped: internet down (nothing changed)")
        return
    conn = db.connect(settings.db_path)
    db.init_db(conn)
    try:
        counts = run(conn, kw, limit=args.limit)
    except Stop as e:
        print(f"stopped: {e} (the current company was not changed)")
        log("read_stopped", path=settings.log_path, why=str(e))
        return
    print(f"read {counts['moved']}, held {counts['held']}, dropped {counts['dropped']}")
    log("read", path=settings.log_path, **counts)


if __name__ == "__main__":
    main()
