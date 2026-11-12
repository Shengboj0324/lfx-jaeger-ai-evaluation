"""Shared agent contract: the verdict tool, the transcript recorder, dispatch."""

from __future__ import annotations

import json
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..mcp_session import ToolSession

VERDICT_TOOL = "submit_verdict"

MECHANISM_CLASSES = [
    "resource_contention",          # waiting on a lock, pool, queue or other shared resource
    "downstream_errors_or_retries",  # failed or retried calls
    "slow_dependency",              # a dependency is uniformly slow, without contention
    "network",                      # transport or connection delays
    "code_inefficiency",            # N+1, serial work that could be parallel, hot loops
    "no_anomaly",                   # the traces show nothing unusual
    "insufficient_evidence",        # the traces cannot support a conclusion
    "other",
]

_NULLABLE_STRING = [{"type": "string"}, {"type": "null"}]

VERDICT_SCHEMA = {
    "type": "object",
    "properties": {
        "locus_service": {"anyOf": _NULLABLE_STRING,
                          "description": "Service of the span where the time was lost, or null."},
        "locus_operation": {"anyOf": _NULLABLE_STRING,
                            "description": "Operation (span name) of that span, or null."},
        "locus_span_id": {"anyOf": _NULLABLE_STRING,
                          "description": "Span ID of a representative locus span, or null."},
        "mechanism_class": {"type": "string", "enum": MECHANISM_CLASSES,
                            "description": "Category of the cause."},
        "mechanism": {"type": "string", "description": "One sentence describing the cause."},
        "evidence_span_ids": {"type": "array", "items": {"type": "string"},
                              "description": "Span IDs whose tool output supports the verdict."},
    },
    "required": ["locus_service", "locus_operation", "locus_span_id", "mechanism_class",
                 "mechanism", "evidence_span_ids"],
    "additionalProperties": False,
}

VERDICT_DESCRIPTION = (
    "Submit the final diagnosis. Call exactly once, after investigating. "
    "Use null locus fields and mechanism_class no_anomaly or insufficient_evidence "
    "when the traces do not support a cause."
)

SYSTEM_PROMPT = (
    "You are an on-call engineer investigating a production report with the Jaeger trace "
    "tools provided. Use the tools to gather evidence before concluding.\n\n"
    "Instructions from the Jaeger server:\n{server_instructions}"
)


def validate_verdict(args: Any) -> str | None:
    """Return an error message if `args` does not match VERDICT_SCHEMA."""
    if not isinstance(args, dict):
        return "verdict must be an object"
    missing = [k for k in VERDICT_SCHEMA["required"] if k not in args]
    if missing:
        return f"missing fields: {missing}"
    extra = set(args) - set(VERDICT_SCHEMA["properties"])
    if extra:
        return f"unknown fields: {sorted(extra)}"
    for key in ("locus_service", "locus_operation", "locus_span_id"):
        if args[key] is not None and not isinstance(args[key], str):
            return f"{key} must be a string or null"
    if not isinstance(args["mechanism"], str):
        return "mechanism must be a string"
    if args["mechanism_class"] not in MECHANISM_CLASSES:
        return f"mechanism_class must be one of {MECHANISM_CLASSES}"
    if not isinstance(args["evidence_span_ids"], list) or \
            not all(isinstance(i, str) for i in args["evidence_span_ids"]):
        return "evidence_span_ids must be an array of strings"
    return None


class Recorder:
    """Append-only JSONL transcript; one file per run."""

    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(path, "w")
        self.turn = 0

    def write(self, kind: str, **data: Any) -> None:
        self._fh.write(json.dumps({"type": kind, "t": round(time.time(), 3), **data},
                                  default=str) + "\n")
        self._fh.flush()

    def close(self) -> None:
        self._fh.close()


@dataclass
class AgentSettings:
    provider: str
    model: str = ""
    max_turns: int = 25
    max_tokens: int = 16000
    effort: str | None = None
    extra: dict = field(default_factory=dict)


@dataclass
class Outcome:
    verdict: dict | None = None
    stop: str = ""


class Agent(ABC):
    def __init__(self, settings: AgentSettings):
        self.settings = settings

    @abstractmethod
    async def run(self, tools: ToolSession, system: str, prompt: str, rec: Recorder) -> Outcome:
        """Drive the investigation and return the submitted verdict, if any."""

    @staticmethod
    async def dispatch(tools: ToolSession, rec: Recorder, name: str, args: Any,
                       outcome: Outcome) -> tuple[str, bool]:
        """Execute one tool call from the model; returns (result text, is_error)."""
        if name == VERDICT_TOOL:
            problem = validate_verdict(args)
            rec.write("verdict_call", turn=rec.turn, arguments=args, error=problem)
            if problem:
                return f"invalid verdict: {problem}", True
            outcome.verdict = args
            return "verdict recorded", False
        known = {t.name for t in tools.tools}
        if name not in known:
            rec.write("tool_call", turn=rec.turn, name=name, arguments=args, is_error=True,
                      bytes=0, latency_s=0.0, text="", unknown_tool=True)
            return f"unknown tool: {name}", True
        if not isinstance(args, dict):
            args = {}
        res = await tools.call(name, args)
        rec.write("tool_call", turn=rec.turn, name=name, arguments=args, is_error=res.is_error,
                  bytes=res.bytes, latency_s=round(res.latency_s, 4), text=res.text)
        return res.text, res.is_error
