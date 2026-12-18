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
