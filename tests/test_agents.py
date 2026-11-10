"""Agent loops against fake model backends and a fake MCP session (no network)."""

import asyncio
import copy
import json
from types import SimpleNamespace

import pytest

from jaeger_eval.agents import AgentSettings, make_agent
from jaeger_eval.agents import ollama_agent
from jaeger_eval.agents.base import Recorder
from jaeger_eval.mcp_session import ToolResult

GOOD = {"locus_service": "mysql", "locus_operation": "SQL SELECT", "locus_span_id": "e1",
        "mechanism_class": "resource_contention", "mechanism": "lock", "evidence_span_ids": ["e1"]}


class FakeTools:
    def __init__(self):
        self.tools = [SimpleNamespace(name="get_critical_path")]
        self.calls = []

    def tool_specs(self):
        return [{"name": "get_critical_path", "description": "", "input_schema": {"type": "object"}}]

    async def call(self, name, args):
        self.calls.append((name, args))
        return ToolResult("segment e1", False, 0.01)


def _events(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


# -- Anthropic ----------------------------------------------------------------

def _block(kind, **kw):
    return SimpleNamespace(type=kind, **kw)


def _response(stop, *blocks):
    usage = SimpleNamespace(input_tokens=100, output_tokens=10, cache_read_input_tokens=50,
                            cache_creation_input_tokens=0)
    return SimpleNamespace(stop_reason=stop, content=list(blocks), usage=usage)


class FakeAnthropic:
    def __init__(self, script):
        self.script = list(script)
        self.requests = []
        self.messages = SimpleNamespace(create=self._create)

    async def _create(self, **params):
        self.requests.append(params)
        return self.script.pop(0)


@pytest.fixture
def anthropic_with(monkeypatch):
    def install(script):
        fake = FakeAnthropic(script)
        monkeypatch.setattr("anthropic.AsyncAnthropic", lambda: fake)
        return fake
    return install


def test_anthropic_loop_records_calls_and_verdict(tmp_path, anthropic_with):
    fake = anthropic_with([
        _response("tool_use", _block("thinking", thinking=""),
                  _block("tool_use", id="u1", name="get_critical_path", input={"trace_id": "t"})),
        _response("tool_use", _block("text", text="done"),
                  _block("tool_use", id="u2", name="submit_verdict", input=GOOD)),
    ])
    rec = Recorder(tmp_path / "run.jsonl")
    agent = make_agent(AgentSettings(provider="anthropic", model="m", effort="medium"))
    out = asyncio.run(agent.run(FakeTools(), "sys", "prompt", rec))
    rec.close()
    assert out.stop == "verdict" and out.verdict == GOOD
    first = fake.requests[0]
    assert first["output_config"] == {"effort": "medium"} and "temperature" not in first
    assert first["tools"][-1]["name"] == "submit_verdict" and first["tools"][-1]["strict"]
    # The second request replays the assistant content (incl. thinking) and the tool result.
    replay = fake.requests[1]["messages"]
    assert replay[1]["content"][0].type == "thinking"
    assert replay[2]["content"][0]["tool_use_id"] == "u1"
    kinds = [e["type"] for e in _events(tmp_path / "run.jsonl")]
    assert kinds == ["model_turn", "tool_call", "model_turn", "verdict_call"]


def test_anthropic_nudges_once_then_gives_up(tmp_path, anthropic_with):
    anthropic_with([_response("end_turn", _block("text", text="it is redis")),
                    _response("end_turn", _block("text", text="still redis"))])
    rec = Recorder(tmp_path / "run.jsonl")
    out = asyncio.run(make_agent(AgentSettings(provider="anthropic", model="m"))
                      .run(FakeTools(), "sys", "prompt", rec))
    rec.close()
    assert out.stop == "no_verdict" and out.verdict is None
    assert [e["type"] for e in _events(tmp_path / "run.jsonl")].count("nudge") == 1


def test_anthropic_refusal_ends_run(tmp_path, anthropic_with):
    anthropic_with([_response("refusal")])
    rec = Recorder(tmp_path / "run.jsonl")
    out = asyncio.run(make_agent(AgentSettings(provider="anthropic", model="m"))
                      .run(FakeTools(), "sys", "prompt", rec))
    rec.close()
    assert out.stop == "refusal"


def test_invalid_verdict_and_unknown_tool_are_errors(tmp_path, anthropic_with):
    fake = anthropic_with([
        _response("tool_use", _block("tool_use", id="u1", name="nope", input={}),
                  _block("tool_use", id="u2", name="submit_verdict", input={"locus_service": "x"})),
        _response("tool_use", _block("tool_use", id="u3", name="submit_verdict", input=GOOD)),
    ])
    rec = Recorder(tmp_path / "run.jsonl")
    out = asyncio.run(make_agent(AgentSettings(provider="anthropic", model="m"))
                      .run(FakeTools(), "sys", "prompt", rec))
    rec.close()
    results = fake.requests[1]["messages"][2]["content"]
    assert [r["is_error"] for r in results] == [True, True]
    assert out.verdict == GOOD


# -- Ollama -------------------------------------------------------------------

def test_ollama_loop(tmp_path, monkeypatch):
    replies = [
        {"message": {"role": "assistant", "content": "",
                     "tool_calls": [{"function": {"name": "get_critical_path",
                                                  "arguments": {"trace_id": "t"}}}]},
         "prompt_eval_count": 500, "eval_count": 20, "done_reason": "stop"},
        {"message": {"role": "assistant", "content": "",
                     "tool_calls": [{"function": {"name": "submit_verdict",
                                                  "arguments": json.dumps(GOOD)}}]},
         "prompt_eval_count": 700, "eval_count": 30, "done_reason": "stop"},
    ]
    bodies = []
    monkeypatch.setattr(ollama_agent, "_post", lambda url, body: (bodies.append(copy.deepcopy(body)), replies.pop(0))[1])
    rec = Recorder(tmp_path / "run.jsonl")
    agent = make_agent(AgentSettings(provider="ollama", model="m", extra={"seed": 1, "temperature": 0.7}))
    tools = FakeTools()
    out = asyncio.run(agent.run(tools, "sys", "prompt", rec))
    rec.close()
    assert out.verdict == GOOD and tools.calls == [("get_critical_path", {"trace_id": "t"})]
    assert bodies[0]["options"] == {"seed": 1, "temperature": 0.7}
    assert bodies[1]["messages"][-1] == {"role": "tool", "content": "segment e1",
                                         "tool_name": "get_critical_path"}
