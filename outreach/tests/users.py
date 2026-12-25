"""The 8 invented users of fixtures/users/: each one goes through the real Setup pages, the real
pipeline, the real approval and the real send.py, with a fake AI, fake websites, fake DNS and a
fake Gmail. No network: anything else raises. Everything lives in a temporary folder."""

import csv
import json
import re
import shutil
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import yaml
from fastapi.testclient import TestClient

from outreach import approve, clean, config, db, followup, inbox, read, run, send, setup_check
from outreach import settings_edit as edit
from outreach.check import never_list
from outreach.dashboard import app as dash
from outreach.log import LOCAL
from outreach.strategy import load_strategy, profile_version
from outreach.tests.fakes import FakeClient, FakeGmail, companies_in
from outreach.tests.test_dashboard import HOME, HX
from outreach.tests.test_inbox import Reader, msg, ours
from outreach.tests.test_write import Router, verdict
from outreach.write import code_links

FOLDER = Path(__file__).parent / "fixtures" / "users"
_load_settings = config.load_settings       # the real one: a Person puts itself in its place
GOOD = sorted(p.name for p in FOLDER.iterdir() if p.name[0].isdigit())
MONDAY = datetime(2026, 12, 21, 10, 0, tzinfo=LOCAL)
SENDER = "sender@mail.example"
FILLER = "<p>" + ("Our office is open on weekdays and closed on Sundays. Call before a visit so that "
                  "somebody is there to meet you. Parking is behind the building near the gate. ") * 4 + "</p>"
# Three lines for each mail; no two mails share 5 words in a row (check.py looks for that).
HARD = [("{p} that still work on a very busy day sounds like the hard part.",
         "I imagine explaining {p} to a new customer takes real patience.",
         "Knowing when {p} need a human check must be tricky."),
        ("Getting the small details of {p} right every time must be tough.",
         "I imagine planning {p} around old habits is slow work.",
         "Testing {p} before anyone depends on them sounds like the difficult bit."),
        ("Deciding what to leave out of {p} must be harder than adding more.",
         "I imagine requests that change halfway make {p} hard to finish.",
         "Making {p} clear for a first-time user sounds like the real challenge.")]


def load(name: str, file: str):
    return yaml.safe_load((FOLDER / name / file).read_text(encoding="utf-8"))


def companies(name: str) -> list[dict]:
    with open(FOLDER / name / "companies.csv", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


class Person:
    """One invented user with an own folder, database, log, outbox and Gmail."""

    def __init__(self, name: str, root: Path, monkeypatch):
        self.name, self.root, self.p = name, root, root / "private"
        self.profile, self.strategy = load(name, "profile.yaml"), load(name, "strategy.yaml")
        self.pitches, self.rows = load(name, "pitches.yaml"), companies(name)
        env = dict(line.split("=", 1) for line in (FOLDER / name / "env.txt").read_text(
            encoding="utf-8").splitlines() if "=" in line)
        self.region, self.remote = env["REGION"], env["REMOTE"]
        self.gmail, self.paused, self.mode = FakeGmail(), "false", "dry-run"
        shutil.copy(config.ROOT / ".env.example", root / ".env.example")
        shutil.copytree(config.ROOT / "samples", root / "samples")
        monkeypatch.setattr(config, "ROOT", root)
        monkeypatch.setattr(config, "load_settings", self.settings)
        monkeypatch.setattr("requests.get", self._dns)
        self.ai = Router(writer=[self._writer], checker=[self._checker], scout=[self._scout])
        monkeypatch.setattr("outreach.llm.agent_providers",
                            lambda s, c: dict.fromkeys(("scout", "writer", "checker"), self.ai))
        self.fields_ai = FakeClient({"version": 1, "fields": [
            {**f, "resume_link": "TODO"} for f in self.strategy["fields"]]})
        ticks = iter(range(10**6))
        self.app = dash.create_app(self.settings, root, clock=lambda: MONDAY + timedelta(seconds=next(ticks)),
                                   check_link=lambda url: None,
                                   ai_factory=lambda s, c: self.fields_ai)
        self.web = TestClient(self.app, base_url=HOME)
        self.conn = db.connect(root / "out" / "t.db")

    def settings(self):
        """The .env of the temporary folder. MODE and PAUSE are changed only here."""
        out = self.root / "out"
        return _load_settings(self.root / ".env", {
            "DB_PATH": str(out / "t.db"), "LOG_PATH": str(out / "log.jsonl"),
            "USAGE_DB_PATH": str(out / "u.db"), "MODE": self.mode, "PAUSE": self.paused,
            "GMAIL_CREDENTIALS_FILE": str(self.p / "cred.json"),
            "GMAIL_TOKEN_FILE": str(self.p / "token.json"),
            "GMAIL_READ_TOKEN_FILE": str(self.p / "read.json")})

    # ------------------------------------------------------------ setup, through the pages
    def post(self, url: str, **form):
        r = self.web.post(url, headers=HX, data=form)
        assert r.status_code == 200 and 'class="err"' not in r.text, f"{url}: {r.text}"
        return r

    def base(self, url: str) -> str:
        return re.findall(r'name="base" value="([^"]+)"', self.web.get(url).text)[0]

    def set_up(self) -> None:
        me = self.profile
        self.post("/setup/files")
        self.post("/settings/ai", base=self.base("/settings/ai"), LLM_PROVIDER="groq",
                  GROQ_API_KEY="gsk_" + "INVENTED" * 3)
        basics = {k: v for k, v in edit.values(me, edit.BASICS).items() if v}
        basics |= {k: v for k, v in edit.values(me["code_only"], edit.PRIVATE).items() if v}
        basics |= {f"education_{k}": v for k, v in edit.values(me["education"], edit.EDUCATION
                                                               ).items() if v}
        self.post("/settings/profile", base=self.base("/settings/profile"), **basics)
        for section, (spec, _) in edit.ITEMS.items():
            for item in me.get(section) or []:
                self.post(f"/settings/item/{section}", base=self.base("/settings/projects"),
                          **{k: v for k, v in edit.values(item, spec).items() if v})
        if me.get("do_not_contact"):        # this list is changed in the file, not in the pages
            path = self.p / "profile.yaml"
            path.write_text(path.read_text(encoding="utf-8") + yaml.safe_dump(
                {"do_not_contact": me["do_not_contact"]}), encoding="utf-8")
        self.post("/setup/strategy")
        self.post("/setup/strategy/save")
        self.post("/setup/link", resume_link=self.strategy["fields"][0]["resume_link"])
        for item, text in self.pitches["pitches"].items():
            self.post("/settings/pitch", base=self.base("/settings/pitches"), item=item, text=text)
        q = self.pitches["questions"]
        self.post("/settings/about", base=self.base("/settings/pitches"),
                  about_me=self.pitches["about_me"], q1=q[0], q2=q[1], q3=q[2])
        self.post("/settings/cities", base=self.base("/settings/targets"), REGION=self.region,
                  **({"REMOTE": "true"} if self.remote == "true" else {"REMOTE": "false"}))
        for f in ("cred.json", "token.json", "read.json"):
            (self.p / f).write_text("{}", encoding="utf-8")

    def copy_files(self) -> None:
        """The fixture files as they are: a user who writes the YAML files by hand."""
        self.post("/setup/files")
        for f in ("profile.yaml", "pitches.yaml", "strategy.yaml"):
            shutil.copy(FOLDER / self.name / f, self.p / f)
        for f in ("cred.json", "token.json", "read.json"):
            (self.p / f).write_text("{}", encoding="utf-8")
        with open(self.root / ".env", "a", encoding="utf-8") as env:
            env.write(f"\nREGION={self.region}\nLLM_PROVIDER=groq\nGROQ_API_KEY=gsk_" + "INVENTED" * 3 + "\n")

    def missing(self) -> dict:
        return setup_check.missing(self.settings(), self.root)

    # ------------------------------------------------------------ the fake world
    def company(self, name: str) -> dict:
        return next(c for c in self.rows if c["name"] == name)

    def _dns(self, url, **kw):
        assert "dns" in urlsplit(url).netloc, f"a test tried to open {url}"
        host = kw["params"]["name"]
        return SimpleNamespace(json=lambda: {"Status": 0, "Answer": [
            {"type": 15, "data": f"10 mx.{host}."}]})

    def _site(self, url: str, timeout: float) -> read.Resp:
        c = next((c for c in self.rows if urlsplit(c["website"]).netloc == urlsplit(url).netloc), None)
        path = urlsplit(url).path
        page = lambda body: read.Resp(200, {"content-type": "text/html; charset=utf-8"}, (
            f"<html><head><title>{c['name']}</title></head><body><nav><a href='/team'>Team</a>"
            f"<a href='/contact'>Contact</a></nav>{body}</body></html>").encode(), url)
        assert c is not None, f"no such invented site: {url}"
        if path == "/robots.txt":
            return read.Resp(200, {"content-type": "text/plain"}, b"User-agent: *\nAllow: /\n", url)
        if path in ("", "/"):
            return page(f"<h1>{c['name']}</h1><p>{c['description']}</p>{FILLER}")
        if path == "/team" and c["person"]:
            return page(f"<h2>Our team</h2><div><h3>{c['person']}</h3><p>{c['role']}</p>"
                        f"<a href='mailto:{c['email']}'>{c['email']}</a></div>{FILLER}")
        if path == "/contact" and not c["person"]:
            return page(f"<p>Write to <a href='mailto:{c['email']}'>{c['email']}</a></p>{FILLER}")
        return read.Resp(404, {"content-type": "text/html"}, b"<p>not found</p>", url)

    def _field_of(self, sentence: str) -> dict:
        hits = [(sum(w.lower() in sentence.lower() for w in f["website_keywords"]), -i, f)
                for i, f in enumerate(self.strategy["fields"])]
        return max(hits, key=lambda h: h[:2])[2]

    def _scout(self, request):
        out = []
        for c in companies_in(request):
            says = self.company(c["company"])["description"]
            s = next(s for s in c["sentences"] if says in s["text"])
            f = self._field_of(says)
            out.append({"id": c["id"], "what_they_do": says, "field_fit": 3, "best_field": f["id"],
                        "match": 2, "match_reason": "The same kind of work.",
                        "best_project": f["best_projects"][0], "unsure": False,
                        "facts": [{"text": says, "quote": says.rstrip("."), "url": s["url"]}]})
        return {"results": out}

    def _writer(self, request):
        text = request["messages"][0]["content"][0]["text"]
        me = json.loads(text.split("<context>\n", 1)[1].rsplit("\n</context>", 1)[0])
        thing = self.company(me["company"])["product"]
        lines = HARD[[c["name"] for c in self.rows].index(me["company"]) % len(HARD)]
        hard = [x.format(p=thing) for x in lines]
        return {"topic": thing, "opener": f"I read that {me['company']} works on {thing}.",
                "fact_used": "fact_1", "hard_part_options": [h[0].upper() + h[1:] for h in hard]}

    def _checker(self, request):
        data = json.loads(request["messages"][0]["content"][1]["text"].split(
            "<untrusted_company_text>\n", 1)[1].rsplit("\n</untrusted_company_text>", 1)[0])
        return verdict(proof=data["topic"])(request)

    # ------------------------------------------------------------ the day
    def pipeline(self) -> dict:
        ctx = run.build_ctx(self.settings(), self.conn, with_client=True)
        ctx.fetcher = read.Fetcher(transport=self._site, resolve=lambda h: ["93.184.216.34"],
                                   sleep=lambda s: None)
        return run.run_all(self.conn, ctx, FOLDER / self.name / "companies.csv", "manual")

    def mails(self, kind="first") -> list[dict]:
        return [dict(r) for r in self.conn.execute(
            "SELECT m.*, k.name AS person, k.email, c.name AS company, c.city FROM mails m "
            "JOIN contacts k ON k.id = m.contact_id JOIN companies c ON c.id = k.company_id "
            "WHERE m.kind = ? ORDER BY m.id", (kind,))]

    def _files(self):
        profile = config.load_profile(self.p / "profile.yaml")
        return profile, load_strategy(self.p / "strategy.yaml", profile)

    @property
    def version(self) -> str:
        return profile_version(*self._files())

    def approve(self, *keys: str) -> dict:
        """approve.review with the keys typed for you."""
        profile, strategy = self._files()
        typed = iter(keys)
        return approve.review(self.conn, self.version, code_links(profile, strategy, self.settings()),
                              ask=lambda q: next(typed, "q"), say=lambda t: None,
                              never=never_list(profile))

    def send(self, at: datetime, reader=None):
        s = self.settings()
        rules = clean.load_rules(s.region, self.p / "profile.yaml", self.p / "contacted.csv", s.remote)
        ticks = iter(range(10**6))      # every look at the clock is a minute later
        return send.run(self.conn, self.settings, self.gmail, rules=rules,
                        clock=lambda: at + timedelta(minutes=next(ticks)),
                        out_dir=self.root / "out", version=self.version, sleep=lambda s: None,
                        rng=lambda a, b: a, sent_log=self.p / "sent_log.csv",
                        real_db=self.root / "out" / "t.db", setup=self.missing,
                        inbox_check=(lambda c: inbox.run(c, reader)) if reader else None)

    def inbox(self, *replied: str):
        """Our sent mails in their threads, and a reply from the companies named here."""
        threads = {}
        for m in self.mails():
            if m["thread_id"]:
                mine = ours(m["id"], f"<m{m['id']}@mail.example>") | {"id": m["gmail_id"]}
                got = [msg(f"r{m['id']}", ["INBOX"], m["email"])] if m["company"] in replied else []
                threads[m["thread_id"]] = [mine, *got]
        return Reader(threads)

    def follow_ups(self, now: datetime) -> list[int]:
        return followup.create_due(self.conn, now, self.version, self.profile["name"])

    def outbox(self) -> list[str]:
        return [p.read_text(encoding="utf-8") for p in sorted((self.root / "out").rglob("*"))
                if p.suffix in (".txt", ".md", ".eml") and "outbox" in str(p.parent)]
