"""Groq provider, free-plan limiter, strict schemas, provider cache keys.
Fake post and clock: no network and no real waiting."""

import json
import re
from types import SimpleNamespace

import pytest

from outreach import db, llm, scout
from outreach.config import load_settings
from outreach.schemas import (CheckerOutput, CoachOutput, ReplyOutput, ScoutBatchOutput,
                              WriterOutput)
from outreach.strategy import Strategy
from outreach.tests.fakes import FakeClient
from outreach.tests.test_llm import Out
from outreach.tests.test_scout import PROFILE, STRATEGY, add, answer_all, good, stage


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "test.db")
    db.init_db(c)
    yield c
    c.close()


class Clock:
    def __init__(self):
        self.now = 1_000_000.0
        self.said: list[str] = []
        self.slept: list[float] = []

    def time(self):
        return self.now

    def sleep(self, s):
        self.slept.append(s)
        self.now += s

    def say(self, text):
        self.said.append(text)


def resp(status=200, content=None, headers=None, error=None, usage=None, finish="stop",
         code=None):
    body = ({"error": {"message": error or "x", "code": code}} if status != 200 else
            {"choices": [{"message": {"content": content}, "finish_reason": finish}],
             "usage": usage or {"prompt_tokens": 500, "completion_tokens": 100}})
    return SimpleNamespace(status_code=status, headers=headers or {}, json=lambda: body)


class FakePost:
    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    def __call__(self, url, headers, body):
        self.calls.append((url, headers, body))
        a = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(a, BaseException):
            raise a
        return a


def groq(conn, post, clock=None, **limits):
    clock = clock or Clock()
    lim = llm.Limiter(conn, "groq", limits.get("rpm", 10), limits.get("rpd", 100),
                      limits.get("tpm", 8000), limits.get("tpd", 200_000),
                      clock.time, clock.sleep, clock.say)
    return llm.GroqProvider("gsk_FAKE_KEY_1234", lim, post, clock.sleep, clock.say), clock


def call(provider, budget=None, **kw):
    return llm.call_agent(provider, model="openai/gpt-oss-120b", system="RULES",
                          context="SIDE", untrusted="COMPANY", output_model=Out,
                          budget=budget or llm.Budget(100_000), max_tokens=500, **kw)


GOOD = json.dumps({"answer": "ok", "n": 1})


# ---------------------------------------------------------------- request shape

def test_groq_request_shape_and_tokens(conn):
    post = FakePost(resp(content=GOOD, usage={"prompt_tokens": 600, "completion_tokens": 80,
                                              "prompt_tokens_details": {"cached_tokens": 200}}))
    provider, _ = groq(conn, post)
    budget = llm.Budget(100_000)
    assert call(provider, budget).data.n == 1
    url, headers, body = post.calls[0]
    assert url == "https://api.groq.com/openai/v1/chat/completions"
    assert "tools" not in body and "tool_choice" not in body
    assert body["reasoning_effort"] == "low"
    assert body["max_completion_tokens"] > 500            # room for reasoning tokens
    fmt = body["response_format"]
    assert fmt["type"] == "json_schema" and fmt["json_schema"]["strict"] is True
    assert body["messages"][0] == {"role": "system", "content": "RULES"}
    user = body["messages"][1]["content"]
    assert user.index("SIDE") < user.index("<untrusted_company_text>") and "COMPANY" in user
    assert user.rstrip().endswith("</untrusted_company_text>")          # company text is last
    assert (budget.input_used, budget.cached_used, budget.output_used) == (400, 200, 80)


def test_key_only_in_authorization_header(conn):
    post = FakePost(resp(content=GOOD))
    provider, _ = groq(conn, post)
    call(provider)
    _, headers, body = post.calls[0]
    assert "gsk_FAKE_KEY_1234" in headers["Authorization"]
    assert "gsk_FAKE_KEY_1234" not in json.dumps(body)


def test_groq_bad_json_retried_once_then_none(conn):
    post = FakePost(resp(content="nope"))
    provider, _ = groq(conn, post)
    assert call(provider).data is None and len(post.calls) == 2
    assert "not valid" in post.calls[1][2]["messages"][-1]["content"]


def test_groq_length_cut_counts_as_bad(conn):
    post = FakePost(resp(content="{", finish="length"), resp(content=GOOD))
    provider, _ = groq(conn, post)
    assert call(provider).data.n == 1 and len(post.calls) == 2


# ---------------------------------------------------------------- strict schemas

AGENT_MODELS = [ScoutBatchOutput, Strategy, WriterOutput, CheckerOutput, ReplyOutput,
                CoachOutput, Out]
BANNED = {"minimum", "maximum", "minLength", "maxLength", "minItems", "maxItems", "pattern",
          "default", "title", "multipleOf"}


def _walk(node, seen):
    if isinstance(node, dict):
        if node.get("type") == "object" or "properties" in node:
            assert node["additionalProperties"] is False
            assert set(node["required"]) == set(node["properties"])   # every field required
        assert not BANNED & set(node), BANNED & set(node)
        seen.append(node)
        for v in node.values():
            _walk(v, seen)
    elif isinstance(node, list):
        for v in node:
            _walk(v, seen)


@pytest.mark.parametrize("model", AGENT_MODELS, ids=lambda m: m.__name__)
def test_strict_schema_for_every_agent_model(model):
    seen = []
    _walk(llm.strict_schema(model), seen)
    assert seen


def test_optional_fields_are_nullable_and_required():
    schema = llm.strict_schema(ScoutBatchOutput)
    result = schema["$defs"]["ScoutOutput"]
    assert "best_field" in result["required"] and "best_project" in result["required"]
    assert {"type": "null"} in result["properties"]["best_field"]["anyOf"]
    # and the Pydantic limits still apply in code
    with pytest.raises(Exception):
        ScoutBatchOutput.model_validate({"results": [{"id": 1, "what_they_do": "x",
                                                      "field_fit": 9, "match": 0,
                                                      "match_reason": "x", "unsure": False}]})


# ---------------------------------------------------------------- limits

def test_minute_limit_waits_and_says_so(conn):
    post = FakePost(resp(content=GOOD))
    provider, clock = groq(conn, post, rpm=2)
    for _ in range(3):
        call(provider)
    assert len(post.calls) == 3
    assert clock.slept and clock.said[0].startswith("waiting ") and "seconds" in clock.said[0]


def test_token_minute_limit_waits(conn):
    post = FakePost(resp(content=GOOD, usage={"prompt_tokens": 3000, "completion_tokens": 100}))
    provider, clock = groq(conn, post, tpm=5000)
    call(provider)
    call(provider)           # 3,100 used + about 2,200 estimate > 5,000: must wait
    assert clock.slept


def test_one_call_bigger_than_the_minute_limit_stops(conn):
    provider, _ = groq(conn, FakePost(resp(content=GOOD)), tpm=1000)
    with pytest.raises(llm.AccountStop, match="--batch 1"):
        call(provider)


def test_daily_call_limit_stops_and_remembers_restart(conn):
    post = FakePost(resp(content=GOOD))
    provider, clock = groq(conn, post, rpd=2, rpm=50)
    call(provider)
    call(provider)
    with pytest.raises(llm.DailyLimit, match="continue tomorrow"):
        call(provider)
    # a new process (new provider, same database) still knows today's use
    again, _ = groq(conn, post, clock, rpd=2, rpm=50)
    with pytest.raises(llm.DailyLimit):
        call(again)
    clock.now += 86_401                                # next day
    assert call(again).data.n == 1


def test_daily_token_limit_stops(conn):
    provider, _ = groq(conn, FakePost(resp(content=GOOD)), tpd=1_500)
    with pytest.raises(llm.DailyLimit):
        call(provider)


def test_429_minute_waits_retry_after_then_retries(conn):
    post = FakePost(resp(429, headers={"retry-after": "7"}, error="Rate limit on tokens per "
                         "minute (TPM)"), resp(content=GOOD))
    provider, clock = groq(conn, post)
    assert call(provider).data.n == 1
    assert len(post.calls) == 2 and clock.slept[-1] == 8
    assert any("waiting 8 seconds" in s for s in clock.said)


def test_429_minute_gives_up_after_three_retries(conn):
    post = FakePost(resp(429, headers={"retry-after": "1"}, error="tokens per minute (TPM)"))
    provider, clock = groq(conn, post)
    with pytest.raises(llm.AccountStop, match="after 3 waits"):
        call(provider)
    assert len(post.calls) == 4 and len(clock.slept) >= 3


def test_429_daily_stops_without_retry(conn):
    post = FakePost(resp(429, headers={"retry-after": "3600"},
                         error="Rate limit reached on requests per day (RPD)"))
    provider, clock = groq(conn, post)
    with pytest.raises(llm.DailyLimit, match="nothing was changed"):
        call(provider)
    assert len(post.calls) == 1


@pytest.mark.parametrize("status,words", [(401, "GROQ_API_KEY"), (403, "403"),
                                          (500, "down"), (400, "refused")])
def test_groq_errors_stop(conn, status, words):
    provider, _ = groq(conn, FakePost(resp(status, error="bad schema")))
    with pytest.raises(llm.AccountStop, match=words) as e:
        call(provider)
    assert "gsk_" not in str(e.value)


def test_groq_network_error_stops_without_key(conn):
    provider, _ = groq(conn, FakePost(ConnectionError("Bearer gsk_FAKE_KEY_1234")))
    with pytest.raises(llm.AccountStop) as e:
        call(provider)
    assert "gsk_" not in str(e.value)


# ---------------------------------------------------------------- settings and cache

def test_provider_defaults_and_hidden_key():
    s = load_settings(env_file=None, environ={"LLM_PROVIDER": "groq", "GROQ_API_KEY": "gsk_X1"})
    assert (s.scout_model, s.strategy_model) == ("openai/gpt-oss-120b", "openai/gpt-oss-120b")
    assert "gsk_X1" not in repr(s) and "gsk_X1" not in str(s.model_dump())
    a = load_settings(env_file=None, environ={})
    assert (a.llm_provider, a.scout_model) == ("anthropic", "claude-haiku-5-5")
    s2 = load_settings(env_file=None, environ={"LLM_PROVIDER": "groq", "SCOUT_MODEL": "a/b"})
    assert s2.scout_model == "a/b"
    assert (s.groq_rpm, s.groq_rpd, s.groq_tpm, s.groq_tpd) == (10, 100, 8000, 200_000)


def test_groq_key_missing_stops(tmp_path, conn):
    s = load_settings(env_file=None, environ={"LLM_PROVIDER": "groq"})
    with pytest.raises(llm.AccountStop, match="GROQ_API_KEY is not set"):
        llm.make_provider(s, conn)


def test_usage_is_shared_across_databases(tmp_path):
    shared = llm.usage_db(tmp_path / "usage.db")
    a = db.connect(tmp_path / "a.db")
    b = db.connect(tmp_path / "b.db")
    for run_db in (a, b):
        db.init_db(run_db)
    s = load_settings(env_file=None, environ={"LLM_PROVIDER": "groq", "GROQ_API_KEY": "gsk_X",
                                              "GROQ_RPD": "2"})
    pa = llm.make_provider(s, a, usage_conn=shared)
    pb = llm.make_provider(s, b, usage_conn=shared)
    pa.limiter.record(100)
    pa.limiter.record(100)       # two calls made through database a
    with pytest.raises(llm.DailyLimit):
        pb.limiter.acquire(100)  # database b sees them
    assert a.execute("SELECT COUNT(*) FROM llm_usage").fetchone()[0] == 0   # not in the run db


def test_make_provider_opens_the_usage_file_from_settings(tmp_path):
    run_db = db.connect(tmp_path / "run.db")
    db.init_db(run_db)
    s = load_settings(env_file=None, environ={"LLM_PROVIDER": "groq", "GROQ_API_KEY": "gsk_X",
                                              "USAGE_DB_PATH": str(tmp_path / "u.db")})
    llm.make_provider(s, run_db).limiter.record(50)
    assert llm.usage_db(tmp_path / "u.db").execute("SELECT SUM(tokens) FROM llm_usage"
                                                   ).fetchone()[0] == 50
    assert run_db.execute("SELECT COUNT(*) FROM llm_usage").fetchone()[0] == 0


def test_import_usage_skips_duplicates_and_databases_without_the_table(tmp_path):
    import sqlite3
    one, two = db.connect(tmp_path / "one.db"), db.connect(tmp_path / "two.db")
    for c in (one, two):
        db.init_db(c)
        c.execute("INSERT INTO llm_usage (provider, at, tokens) VALUES ('groq', 1000.5, 700)")
        c.commit()
    two.execute("INSERT INTO llm_usage (provider, at, tokens) VALUES ('groq', 2000.5, 300)")
    two.commit()
    sqlite3.connect(tmp_path / "old.db").execute("CREATE TABLE x (a)").connection.close()
    shared = llm.usage_db(tmp_path / "usage.db")
    paths = [tmp_path / "one.db", tmp_path / "two.db", tmp_path / "old.db", tmp_path / "none.db"]
    assert llm.import_usage(shared, paths) == 2
    assert llm.import_usage(shared, paths) == 0     # a second import adds nothing
    assert shared.execute("SELECT SUM(tokens) FROM llm_usage").fetchone()[0] == 1000


def test_cache_key_includes_provider_and_model(conn):
    item = {"id": 1}
    k = lambda tag: llm.cache_key("scout", tag, "v1", "p1", item)
    assert k("groq:openai/gpt-oss-120b") != k("anthropic:openai/gpt-oss-120b")
    assert k("groq:openai/gpt-oss-120b") != k("groq:other")


def test_scout_works_through_groq_and_cache_is_per_provider(conn):
    a = add(conn, "Agentloop AI")
    ans = answer_all()

    def post(url, headers, body):
        text = body["messages"][1]["content"]
        start = text.index("<untrusted_company_text>\n") + len("<untrusted_company_text>\n")
        companies = json.loads(text[start:text.index("\n</untrusted_company_text>")])
        reply = {"results": [good(c["id"], c["company"]) for c in companies]}
        return resp(content=json.dumps(reply))

    provider, _ = groq(conn, post)
    scout.run(conn, provider, PROFILE, STRATEGY, llm.Budget(100_000),
              model="openai/gpt-oss-120b")
    assert stage(conn, a)["stage"] == "scouted"
    # the same company scored by Anthropic must NOT reuse the Groq answer
    db.reopen_for_rescore(conn, a, "test")
    client = FakeClient(ans)
    scout.run(conn, client, PROFILE, STRATEGY, llm.Budget(100_000), model="openai/gpt-oss-120b")
    assert len(client.requests) == 1


# ---------------------------------------------------------------- Anthropic credit message

def test_anthropic_no_credit_message():
    import anthropic
    import httpx2
    req = httpx2.Request("POST", "https://x.example/v1/messages")
    err = anthropic.BadRequestError(
        "Your credit balance is too low to access the Anthropic API.",
        response=httpx2.Response(400, request=req), body=None)
    with pytest.raises(llm.AccountStop, match="no credit: add some in the Console"):
        llm.call_agent(FakeClient(err), model="m", system="s", context="c", untrusted="u",
                       output_model=Out, budget=llm.Budget(100_000))


# ---------------------------------------------------------------- customer voice

def _fact_problem(sentence, name="Vorna"):
    sents = [scout.Sentence(text=sentence, url="https://x.example/")]
    f = scout.Fact(text="t", quote=sentence[:60], url="https://x.example/")
    return scout.fact_problem(f, name, sents)


def test_vorna_customer_quote_dropped():
    s = "Vorna’s platform is easy to use and integrates smoothly with our products."
    assert _fact_problem(s) == "customer quote or praise"


@pytest.mark.parametrize("s", ["We build AI agents for our customers in India.",
                               "Our platform automates calls for banks and clinics."])
def test_real_company_sentences_kept(s):
    assert _fact_problem(s, "Vorna") is None


def test_recheck_applies_new_rule_from_cache_with_zero_calls(conn):
    a = add(conn, "Agentloop AI")
    praise = "Agentloop AI's platform is easy to use and integrates smoothly with our products."
    with conn:
        conn.execute("INSERT INTO sentences (company_id, url, text, score) VALUES (?,?,?,?)",
                     (a, "https://agentloopai.example/", praise, 1.0))
    fact = {"text": "Easy to use", "quote": praise[:50], "url": "https://agentloopai.example/"}
    real = good(a, "Agentloop AI")["facts"][0]
    client = FakeClient(answer_all(**{"Agentloop AI": {"facts": [fact, real]}}))
    scout.run(conn, client, PROFILE, STRATEGY, llm.Budget(100_000))
    saved = json.loads(stage(conn, a)["scout_json"])
    assert [d["reason"] for d in saved["dropped_facts"]] == ["customer quote or praise"]
    # now the cache must be enough: rechecking makes no call
    counts = scout.recheck(conn, PROFILE, STRATEGY, "claude-haiku-5-5", "anthropic")
    assert counts["moved"] == 1 and len(client.requests) == 1


def test_recheck_refuses_when_cache_missing(conn):
    a = add(conn, "Agentloop AI")
    scout.run(conn, FakeClient(answer_all()), PROFILE, STRATEGY, llm.Budget(100_000))
    with conn:
        conn.execute("DELETE FROM llm_calls")
    with pytest.raises(llm.AccountStop, match="not in the cache"):
        scout.recheck(conn, PROFILE, STRATEGY, "claude-haiku-5-5", "anthropic")
    assert stage(conn, a)["stage"] == "scouted"


# ---------------------------------------------------------------- bad JSON from Groq (400)

BAD_JSON = dict(status=400, error="Failed to validate JSON. Please adjust your prompt.",
                code="json_validate_failed")


def test_groq_json_validate_failed_is_a_bad_answer_retried_once(conn):
    post = FakePost(resp(**BAD_JSON), resp(content=GOOD))
    provider, _ = groq(conn, post)
    assert call(provider).data.n == 1 and len(post.calls) == 2
    post = FakePost(resp(**BAD_JSON))
    provider, _ = groq(conn, post)
    assert call(provider).data is None and len(post.calls) == 2    # no stop, no third call


def test_other_400_still_stops(conn):
    provider, _ = groq(conn, FakePost(resp(400, error="bad schema", code="invalid_request")))
    with pytest.raises(llm.AccountStop, match="refused"):
        call(provider)


def scout_post(good_for):
    """A fake Groq for Scout: valid JSON only when the request has at most good_for companies;
    a bigger request gets the 400."""
    def post(url, headers, body):
        text = body["messages"][1]["content"]
        companies = json.loads(re.search(
            r"<untrusted_company_text>\n(.*)\n</untrusted_company_text>", text, re.S).group(1))
        if len(companies) > good_for:
            return resp(**BAD_JSON)
        return resp(content=json.dumps(
            {"results": [good(c["id"], c["company"]) for c in companies]}))
    return post


def fast_groq(conn, post):
    return groq(conn, post, tpm=10**9, rpm=10**4, rpd=10**6)[0]


def test_scout_splits_a_batch_that_gets_no_valid_json(conn):
    for n in ("Agentloop AI", "Bolt Labs", "Cedar Works"):
        add(conn, n)
    scout.run(conn, fast_groq(conn, scout_post(good_for=1)), PROFILE, STRATEGY,
              llm.Budget(10**7), batch=3)
    reasons = [r[0] for r in conn.execute("SELECT reason FROM companies")]
    assert "AI could not give valid JSON" not in reasons
    assert conn.execute("SELECT COUNT(*) FROM companies WHERE stage = 'read'").fetchone()[0] == 0


def test_company_that_fails_alone_is_held_and_five_in_a_row_stop_the_run(conn):
    for n in ("Agentloop AI", "Bolt Labs", "Cedar Works"):
        add(conn, n)
    provider = fast_groq(conn, scout_post(good_for=0))
    scout.run(conn, provider, PROFILE, STRATEGY, llm.Budget(10**7), batch=3)
    held = conn.execute("SELECT stage, reason FROM companies").fetchall()
    assert {tuple(r) for r in held} == {("held", "AI could not give valid JSON")}
    for i in range(7):                                    # more companies, same failure
        add(conn, f"Extra Co{i}", sentences=[f"Extra Co{i} builds voice agents."])
    with pytest.raises(llm.AccountStop, match="5 companies in a row"):
        scout.run(conn, provider, PROFILE, STRATEGY, llm.Budget(10**7), batch=1)
    assert conn.execute("SELECT COUNT(*) FROM companies WHERE stage = 'read'").fetchone()[0] == 2


def test_a_bad_json_answer_counts_in_the_daily_use(conn):
    provider, _ = groq(conn, FakePost(resp(**BAD_JSON)))
    call(provider)
    rows = [r[0] for r in conn.execute("SELECT tokens FROM llm_usage")]
    assert len(rows) == 2 and all(t > 0 for t in rows)       # both tries
