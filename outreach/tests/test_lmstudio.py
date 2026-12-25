"""LM Studio provider and per-agent providers, against a fake LM Studio server on localhost."""

import json
import re
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from outreach import db, llm, scout
from outreach.config import ConfigError, load_settings
from outreach.tests.test_llm import Out
from outreach.tests.test_scout import PROFILE, STRATEGY, add, good

MODEL = "openai/gpt-oss-20b"
GOOD = json.dumps({"answer": "ok", "n": 1})


class Fake:
    """What the fake server answers, and every chat request it got."""

    def __init__(self):
        self.ids = [MODEL]
        self.loaded = [{"id": MODEL, "config": {"context_length": 16384}}]
        self.answer = lambda body: {"content": GOOD}
        self.usage = {"prompt_tokens": 500, "completion_tokens": 100}
        self.chats: list[tuple[dict, dict]] = []      # (headers, body)


@pytest.fixture
def server():
    fake = Fake()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, data, code=200):
            raw = json.dumps(data).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if self.path == "/v1/models":
                self._send({"data": [{"id": i, "object": "model"} for i in fake.ids]})
            elif self.path == "/api/v1/models":
                self._send({"models": [{"key": MODEL, "loaded_instances": fake.loaded,
                                        "max_context_length": 131072}]})
            else:
                self._send({"error": "no"}, 404)

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            fake.chats.append((dict(self.headers), body))
            msg = fake.answer(body)
            self._send({"choices": [{"message": msg, "finish_reason": "stop"}],
                        "usage": fake.usage})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    fake.base = f"http://127.0.0.1:{srv.server_address[1]}/v1"
    yield fake
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "test.db")
    db.init_db(c)
    yield c
    c.close()


def provider(fake) -> llm.LMStudioProvider:
    return llm.LMStudioProvider(MODEL, fake.base)


def call(p, untrusted="COMPANY", max_tokens=500):
    return llm.call_agent(p, model=MODEL, system="RULES", context="SIDE", untrusted=untrusted,
                          output_model=Out, budget=llm.Budget(10**7), max_tokens=max_tokens)


# ---------------------------------------------------------------- start check

def test_check_reads_loaded_context_length(server):
    assert provider(server).check() == 16384


def test_server_not_running_stops_clearly():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()                                         # nothing listens on this port now
    with pytest.raises(llm.AccountStop, match="LM Studio is not running"):
        llm.LMStudioProvider(MODEL, f"http://127.0.0.1:{port}/v1").check()


def test_model_missing_or_not_loaded_stops_before_any_chat(server):
    server.ids = ["other-model"]
    with pytest.raises(llm.AccountStop, match="does not have the model"):
        provider(server).check()
    server.ids, server.loaded = [MODEL], []
    p = provider(server)
    with pytest.raises(llm.AccountStop, match="not loaded"):
        call(p)                                       # complete() checks first
    assert server.chats == []


# ---------------------------------------------------------------- calls

def test_call_through_lmstudio_is_strict_json_and_checked_by_pydantic(server):
    ans = call(provider(server))
    assert ans.data == Out(answer="ok", n=1)
    headers, body = server.chats[0]
    assert "Authorization" not in headers
    assert body["model"] == MODEL and "tools" not in body
    fmt = body["response_format"]
    assert fmt["type"] == "json_schema" and fmt["json_schema"]["strict"] is True
    assert fmt["json_schema"]["schema"]["additionalProperties"] is False
    assert "include_reasoning" not in body


def test_bad_answer_retried_once_then_none(server):
    server.answer = lambda body: {"content": '{"answer": "ok"}'}     # n missing
    assert call(provider(server)).data is None
    assert len(server.chats) == 2


def test_prompt_too_big_for_context_is_never_sent(server):
    server.loaded = [{"id": MODEL, "config": {"context_length": 4096}}]
    with pytest.raises(llm.TooBig, match="at least"):
        call(provider(server), untrusted="x" * 20_000)
    assert server.chats == []


def test_full_context_means_answer_not_used(server):
    server.loaded = [{"id": MODEL, "config": {"context_length": 4096}}]
    server.usage = {"prompt_tokens": 3500, "completion_tokens": 590}
    with pytest.raises(llm.TooBig, match="may have been cut"):
        call(provider(server))


def _scout_answer(body):
    text = body["messages"][1]["content"]
    companies = json.loads(re.search(
        r"<untrusted_company_text>\n(.*)\n</untrusted_company_text>", text, re.S).group(1))
    return {"content": json.dumps({"results": [good(c["id"], c["company"])
                                               for c in companies]})}


def _one_company_fits(conn, server):
    """A context where one company fits and two do not."""
    side = scout.build_side(PROFILE, STRATEGY)
    items = [scout.company_item(conn, r) for r in db.rows_at_stage(conn, "read")]
    base = len(scout.SYSTEM) + len(side.context()) + len(llm.UNTRUSTED_NOTE) + 100
    one = (base + len(scout._untrusted(items[:1]))) // 3
    two = (base + len(scout._untrusted(items))) // 3
    room = scout.MAX_TOKENS + llm.reasoning_room("low")
    assert one < two
    server.loaded = [{"id": MODEL, "config": {"context_length": (one + two) // 2 + room}}]


def test_scout_uses_a_smaller_batch_when_two_do_not_fit(conn, server):
    for n in ("Agentloop AI", "Bolt Labs"):
        add(conn, n)
    _one_company_fits(conn, server)
    server.answer = _scout_answer
    scout.run(conn, provider(server), PROFILE, STRATEGY, llm.Budget(10**7), batch=2)
    assert len(server.chats) == 2                     # one company per call
    assert conn.execute("SELECT COUNT(*) FROM companies WHERE stage = 'read'").fetchone()[0] == 0


def test_scout_stops_when_one_company_does_not_fit(conn, server):
    cid = add(conn, "Agentloop AI")
    server.loaded = [{"id": MODEL, "config": {"context_length": 2000}}]
    with pytest.raises(llm.TooBig):
        scout.run(conn, provider(server), PROFILE, STRATEGY, llm.Budget(10**7), batch=1)
    assert server.chats == []
    row = conn.execute("SELECT stage FROM companies WHERE id = ?", (cid,)).fetchone()
    assert row["stage"] == "read"                     # nothing changed


def test_lmstudio_calls_add_no_groq_usage(conn, server, tmp_path):
    usage = llm.usage_db(tmp_path / "usage.db")
    call(provider(server))
    assert usage.execute("SELECT COUNT(*) FROM llm_usage").fetchone()[0] == 0


def test_cache_tag_includes_provider_and_model(server):
    p = provider(server)
    assert llm.tag(p, MODEL) == f"lmstudio:{MODEL}"
    k = lambda tag: llm.cache_key("scout", tag, "v", "p", {"id": 1})
    assert k(llm.tag(p, MODEL)) != k(f"groq:{MODEL}")


# ---------------------------------------------------------------- settings

def test_per_agent_providers_default_to_llm_provider():
    s = load_settings(env_file=None, environ={"LLM_PROVIDER": "groq"})
    assert (s.scout_provider, s.writer_provider, s.checker_provider) == ("groq",) * 3
    assert s.scout_model == "openai/gpt-oss-120b"


def test_lmstudio_agent_uses_lmstudio_model_others_keep_theirs():
    s = load_settings(env_file=None, environ={
        "LLM_PROVIDER": "groq", "SCOUT_PROVIDER": "lmstudio", "LMSTUDIO_MODEL": MODEL,
        "SCOUT_MODEL": "openai/gpt-oss-120b", "CHECKER_PROVIDER": "anthropic"})
    assert (s.scout_provider, s.scout_model) == ("lmstudio", MODEL)
    assert (s.writer_provider, s.writer_model) == ("groq", "openai/gpt-oss-120b")
    assert (s.checker_provider, s.checker_model) == ("anthropic", "claude-haiku-5-5")
    assert s.strategy_model == "openai/gpt-oss-120b"     # strategy follows LLM_PROVIDER


def test_bad_provider_refused():
    with pytest.raises(ConfigError, match="SCOUT_PROVIDER"):
        load_settings(env_file=None, environ={"SCOUT_PROVIDER": "ollama"})


def test_lmstudio_model_missing_stops(conn):
    s = load_settings(env_file=None, environ={"SCOUT_PROVIDER": "lmstudio"})
    with pytest.raises(llm.AccountStop, match="LMSTUDIO_MODEL is not set"):
        llm.make_provider(s, conn, agent="scout")


def test_agent_providers_share_one_per_provider(conn, monkeypatch):
    made = []
    monkeypatch.setattr(llm, "make_provider",
                        lambda s, c, say=print, agent=None: made.append(agent) or object())
    s = load_settings(env_file=None, environ={"LLM_PROVIDER": "groq",
                                              "SCOUT_PROVIDER": "lmstudio",
                                              "LMSTUDIO_MODEL": MODEL})
    got = llm.agent_providers(s, conn)
    assert made == ["scout", "writer"]               # checker shares the writer's groq
    assert got["writer"] is got["checker"] and got["scout"] is not got["writer"]


def test_lmstudio_scout_batch_defaults_to_one():
    assert scout.default_batch("lmstudio") == 1
    assert scout.default_batch("groq") == scout.BATCH


def test_free_local_calls_do_not_use_up_the_paid_run_limit(server):
    """24 Dec 2026: the local Scout used all 100,000 tokens, so the Writer never started."""
    budget = llm.Budget(5000)
    local = llm.LMStudioProvider(MODEL, base=server.base)
    for _ in range(12):                                         # 600 tokens each: over 5000
        llm.call_agent(local, model=MODEL, system="s", context="c", untrusted=None,
                       output_model=Out, budget=budget, max_tokens=500)
    assert budget.used == 0 and budget.calls == 12 and budget.output_used == 1200


def test_a_slow_local_model_gets_enough_time(monkeypatch):
    seen = []
    monkeypatch.setattr(llm, "real_post", lambda *a, timeout: seen.append(timeout))
    llm.LMStudioProvider(MODEL).post("u", {}, {})
    # 8000 answer tokens (the target fields) at 12 tokens a second
    assert seen[0] >= 8000 / 12


def test_a_busy_lm_studio_is_not_called_groq():                                     # B32
    said = []
    busy = SimpleNamespace(status_code=429, headers={"retry-after": "1"},
                           json=lambda: {"error": {"message": "too many requests"}})
    p = llm.LMStudioProvider("m", post=lambda *a: busy, say=said.append)
    p.context_length, p.sleep = 16384, lambda s: None
    with pytest.raises(llm.AccountStop, match="LM Studio"):
        call(p)
    assert said and "LM Studio" in said[0] and "Groq" not in " ".join(said)
