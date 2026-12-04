"""Tool surfaces: what each arm's agent can see and call."""

import asyncio

import pytest

from jaeger_eval import surfaces
from jaeger_eval.mcp_session import ToolSession

SERVER = ("Intro.\n\n## Investigation Strategy\n\nThese tools support progressive disclosure. "
          "While they can be called in any order, " + surfaces.UPSTREAM_STRATEGY + "\n")


def test_surfaces_share_discovery_and_split_the_rest():
    granular, analytical = surfaces.allowed("granular"), surfaces.allowed("analytical")
    assert surfaces.allowed("full") is None
    assert {"get_services", "find_traces", "read_skill"} <= granular & analytical
    assert granular & analytical == {"get_services", "find_traces", "read_skill"}
    with pytest.raises(ValueError):
        surfaces.allowed("narrow")


@pytest.mark.parametrize("surface", ["granular", "analytical"])
def test_instructions_name_only_available_tools(surface):
    text = surfaces.instructions(surface, SERVER)
    named = {t for t in ("find_spans", "get_trace_topology", "get_span_details",
                         "get_critical_path", "get_trace_errors") if f"`{t}`" in text}
    assert named <= surfaces.allowed(surface)
    assert surfaces.instructions("full", SERVER) == SERVER
    with pytest.raises(ValueError):
        surfaces.instructions(surface, "changed upstream text")


class _Tool:
    def __init__(self, name):
        self.name = name


def test_session_hides_and_refuses_tools_outside_the_surface():
    session = ToolSession(allow=surfaces.allowed("analytical"))
    session.tools = [_Tool(n) for n in ("find_traces", "get_span_details")]
    session.tools = [t for t in session.tools if t.name in session.allow]
    assert [t.name for t in session.tools] == ["find_traces"]
    result = asyncio.run(session.call("get_span_details", {"trace_id": "t", "span_ids": []}))
    assert result.is_error and "unknown tool" in result.text
