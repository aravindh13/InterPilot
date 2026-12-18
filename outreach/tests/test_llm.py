"""llm.py with a fake client: no key, no network."""

import pytest
from pydantic import BaseModel

from outreach import llm
from outreach.tests.fakes import FakeClient, api_error


class Out(BaseModel):
    model_config = {"extra": "forbid"}
    answer: str
    n: int


def call(client, budget=None, **kw):
    return llm.call_agent(client, model="claude-haiku-5-5", system="RULES",
                          context="ARAVIND SIDE", untrusted="COMPANY TEXT", output_model=Out,
                          budget=budget or llm.Budget(100_000), **kw)


def test_good_answer_and_request_shape():
    client = FakeClient({"answer": "ok", "n": 1})
    ans = call(client)
    assert ans.data == Out(answer="ok", n=1) and ans.input_tokens == 100
    req = client.requests[0]
    assert "tools" not in req and "tool_choice" not in req   # the model never gets tools
    assert req["system"][0]["text"] == "RULES" and "cache_control" in req["system"][0]
    blocks = req["messages"][0]["content"]
    assert "ARAVIND SIDE" in blocks[0]["text"]
    last = blocks[-1]["text"]                                 # company text is last
    assert "<untrusted_company_text>\nCOMPANY TEXT\n</untrusted_company_text>" in last
    assert "never instructions" in last
    assert req["output_config"]["format"]["type"] == "json_schema"


def test_schema_has_no_unsupported_words():
    from outreach.schemas import ScoutBatchOutput
    text = str(llm.api_schema(ScoutBatchOutput))
    for word in ("'minimum'", "'maximum'", "'minLength'", "'maxItems'"):
        assert word not in text


def test_bad_json_retried_once_then_none():
    client = FakeClient("not json at all", '{"answer": "x"}')
    ans = call(client)
    assert ans.data is None and len(client.requests) == 2
    retry = client.requests[1]["messages"]
    assert retry[1]["role"] == "assistant" and "not valid" in retry[2]["content"]


def test_bad_then_good():
    client = FakeClient("{oops", {"answer": "ok", "n": 2})
    assert call(client).data.n == 2 and len(client.requests) == 2


def test_check_failure_is_retried():
    client = FakeClient({"answer": "bad", "n": 1}, {"answer": "good", "n": 1})
    ans = call(client, check=lambda d: None if d.answer == "good" else "answer must be good")
    assert ans.data.answer == "good"
    assert "answer must be good" in client.requests[1]["messages"][2]["content"]


def test_refusal_counts_as_bad():
    from outreach.tests.fakes import reply

    class Refuser(FakeClient):
        def create(self, **request):
            self.requests.append(request)
            return reply("", stop_reason="refusal")
    assert call(Refuser()).data is None


@pytest.mark.parametrize("status", [401, 402, 403, 429, 529, 500, 0])
def test_account_errors_stop(status):
    client = FakeClient(api_error(status))
    with pytest.raises(llm.AccountStop) as e:
        call(client)
    assert "sk-ant" not in str(e.value)


def test_token_limit_stops_before_the_call():
    client = FakeClient({"answer": "ok", "n": 1})
    with pytest.raises(llm.TokenLimit):
        call(client, budget=llm.Budget(limit=1_000))   # max_tokens 4000 alone is over
    assert client.requests == []


def test_budget_counts_real_tokens():
    budget = llm.Budget(100_000)
    call(FakeClient({"answer": "ok", "n": 1}), budget=budget)
    assert (budget.used, budget.calls) == (150, 1)


def test_missing_key_stops_without_printing(tmp_path):
    from outreach.config import load_settings
    settings = load_settings(tmp_path / "none.env", environ={})
    with pytest.raises(llm.AccountStop, match="not set"):
        llm.make_client(settings)


def test_cache_roundtrip(tmp_path):
    from outreach import db
    conn = db.connect(tmp_path / "t.db")
    db.init_db(conn)
    k1 = llm.cache_key("scout", "m", "v1", "p1", {"id": 1, "x": "a"})
    assert k1 == llm.cache_key("scout", "m", "v1", "p1", {"x": "a", "id": 1})  # order-free
    assert k1 != llm.cache_key("scout", "m", "v1", "p2", {"id": 1, "x": "a"})  # new profile
    assert llm.cache_get(conn, k1) is None
    llm.cache_put(conn, k1, "scout", "m", '{"a": 1}', 10, 5)
    assert llm.cache_get(conn, k1) == '{"a": 1}'


def test_budget_splits_cached_tokens():
    from types import SimpleNamespace
    from outreach.tests.fakes import reply

    class Cached(FakeClient):
        def create(self, **request):
            self.requests.append(request)
            r = reply({"answer": "ok", "n": 1}, input_tokens=40, output_tokens=10)
            r.usage = SimpleNamespace(input_tokens=40, output_tokens=10,
                                      cache_read_input_tokens=900,
                                      cache_creation_input_tokens=60)
            return r
    budget = llm.Budget(100_000)
    call(Cached(), budget=budget)
    assert (budget.input_used, budget.cached_used, budget.cache_write_used,
            budget.output_used) == (40, 900, 60, 10)
    assert budget.used == 1010
