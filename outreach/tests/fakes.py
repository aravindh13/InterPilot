"""A fake Anthropic client for tests: no key, no network."""

import json
import re
from types import SimpleNamespace

import anthropic
import httpx2

_REQ = httpx2.Request("POST", "https://api.anthropic.example/v1/messages")


def api_error(status: int) -> Exception:
    """A real SDK error object, as the SDK would raise it."""
    if status == 0:
        return anthropic.APIConnectionError(request=_REQ)
    classes = {401: anthropic.AuthenticationError, 403: anthropic.PermissionDeniedError,
               429: anthropic.RateLimitError, 529: anthropic.OverloadedError,
               500: anthropic.InternalServerError}
    cls = classes.get(status, anthropic.APIStatusError)
    return cls("error", response=httpx2.Response(status, request=_REQ), body=None)


def reply(data, stop_reason: str = "end_turn", input_tokens: int = 100,
          output_tokens: int = 50):
    text = data if isinstance(data, str) else json.dumps(data)
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)],
                           usage=SimpleNamespace(input_tokens=input_tokens,
                                                 output_tokens=output_tokens),
                           stop_reason=stop_reason)


class FakeClient:
    """answers: a list; each item is a dict/str (JSON reply), an Exception (raised), or a
    function(request) -> dict/str/Exception. The last item repeats if the list runs out."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests: list[dict] = []

    @property
    def messages(self):
        return self

    def create(self, **request):
        self.requests.append(request)
        a = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if callable(a) and not isinstance(a, type):
            a = a(request)
        if isinstance(a, BaseException):
            raise a
        return reply(a)

    def all_text(self) -> str:
        return json.dumps(self.requests, ensure_ascii=False, default=str)


def companies_in(request) -> list[dict]:
    """The company list Scout sent (inside <untrusted_company_text>)."""
    block = request["messages"][0]["content"][-1]["text"]
    m = re.search(r"<untrusted_company_text>\n(.*)\n</untrusted_company_text>", block, re.S)
    return json.loads(m.group(1))


class FakeGmail:
    """Records what would be sent. fail: {call number: exception}. on_send: run inside a call."""

    def __init__(self, fail=None, on_send=None):
        self.sent, self.calls = [], 0
        self.fail, self.on_send = fail or {}, on_send

    def send(self, *, to, subject, body, thread_id=None, in_reply_to=None):
        self.calls += 1
        self.last = {"to": to, "subject": subject, "body": body, "thread_id": thread_id,
                     "in_reply_to": in_reply_to}
        if self.on_send:
            self.on_send(self.calls)
        if self.calls in self.fail:
            raise self.fail[self.calls]
        self.sent.append(to)
        return {"id": f"g{self.calls}", "threadId": f"t{self.calls}"}


LINK = "https://example.com/cv.pdf"
BODY = ("Hi team,\n\n" + " ".join(["word"] * 60)
        + f"\n\nMy resume: {LINK}\n\nIf this isn't for you, reply no and I won't write again."
          "\n\nAravind")


def seed(conn, n=1, *, status="passed", score=8, warnings=None, body=BODY, version="v1",
         not_ready=None) -> list[int]:
    """n companies, each with one contact and one mail. Returns the mail ids."""
    from outreach import db
    ids = []
    for _ in range(n):
        i = conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0] + 1
        with conn:
            cid = conn.execute(
                "INSERT INTO companies (name, domain, source, stage, score) VALUES "
                "(?, ?, 'test', 'written', ?)", (f"Co{i}", f"co{i}.example", score)).lastrowid
            kid = conn.execute(
                "INSERT INTO contacts (company_id, name, email, source_url, rank) VALUES "
                "(?, 'A B', ?, ?, 1)",
                (cid, f"a@co{i}.example", f"https://co{i}.example/team")).lastrowid
            mid = conn.execute(
                "INSERT INTO mails (contact_id, kind, subject, body, status, warnings, "
                "profile_version, cv_version, not_ready) VALUES (?, 'first', 'Paid intern', ?, "
                "'passed', ?, ?, 'ai_agents', ?)",
                (kid, body, json.dumps(warnings) if warnings else None, version,
                 not_ready)).lastrowid
            if status == "approved":
                conn.execute("UPDATE mails SET status = 'approved', approved_hash = ? "
                             "WHERE id = ?",
                             (db.text_hash("Paid intern", body, f"a@co{i}.example"), mid))
        ids.append(mid)
    return ids
