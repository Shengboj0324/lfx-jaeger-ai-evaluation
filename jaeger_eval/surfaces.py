"""Tool surfaces: which of Jaeger's MCP tools an arm exposes to the agent.

`granular` keeps the data-fetching tools; `analytical` keeps the tools that
return a computed view of a trace. Both keep discovery (`get_services`,
`find_traces`) and `read_skill`. The server's instructions name tools in one
paragraph; for a reduced surface that paragraph is replaced by one naming only
the tools the agent has, so the instructions never point at a missing tool.
"""

from __future__ import annotations

SURFACES: dict[str, tuple[str, ...] | None] = {
    "full": None,
    "granular": ("get_services", "get_span_names", "find_traces", "find_spans",
                 "get_span_details", "get_service_dependencies", "read_skill"),
    "analytical": ("get_services", "find_traces", "get_critical_path", "get_trace_topology",
                   "get_trace_errors", "read_skill"),
}

UPSTREAM_STRATEGY = (
    "prefer starting with `read_skill` (path `SKILL.md`) to choose an analysis approach, then "
    "broad discovery (`get_services`, `find_traces` or `find_spans`) or structural overviews "
    "(`get_trace_topology`) before requesting verbose OTLP details for specific spans."
)

STRATEGY = {
    "granular": (
        "prefer starting with `read_skill` (path `SKILL.md`) to choose an analysis approach, then "
        "broad discovery (`get_services`, `find_traces` or `find_spans`) before requesting "
        "verbose OTLP details for specific spans (`get_span_details`)."
    ),
    "analytical": (
        "prefer starting with `read_skill` (path `SKILL.md`) to choose an analysis approach, then "
        "broad discovery (`get_services`, `find_traces`) before computed views of a trace "
        "(`get_trace_topology`, `get_critical_path`, `get_trace_errors`)."
    ),
}


def allowed(surface: str) -> frozenset[str] | None:
    if surface not in SURFACES:
        raise ValueError(f"unknown tool surface {surface!r}; one of {sorted(SURFACES)}")
    tools = SURFACES[surface]
    return None if tools is None else frozenset(tools)


def instructions(surface: str, server_instructions: str) -> str:
    """The server's instructions, with the tool-naming paragraph fitted to the surface."""
    if allowed(surface) is None:
        return server_instructions
    if UPSTREAM_STRATEGY not in server_instructions:
        raise ValueError("the server's investigation strategy changed; update surfaces.py")
    return server_instructions.replace(UPSTREAM_STRATEGY, STRATEGY[surface])
