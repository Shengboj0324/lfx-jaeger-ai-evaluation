"""Export run trajectories as OpenTelemetry traces with OpenInference attributes.

Each run becomes one trace: an AGENT span for the run, an LLM span per model
turn and a TOOL span per tool call, the verdict included. The attributes follow
the OpenInference semantic conventions (`openinference.span.kind`,
`llm.token_count.*`, `tool.name`, `input.value`, `output.value`), which LLM
evaluation platforms such as Arize Phoenix and Langfuse read from OTLP. The
run's scores are attached to the AGENT span as `eval.*` attributes, so runs can
be filtered by outcome there. The output is OTLP/JSON Lines, the format of the
OpenTelemetry Collector's file exporter: one ExportTraceServiceRequest per run,
so each line stays far below an OTLP receiver's request size limit and can be
POSTed to /v1/traces on its own or read by the Collector's otlpjsonfile receiver.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .paths import SCENARIOS
from .scoring import load_events, score_run

MAX_TEXT = 16_384  # characters of tool output kept per span


def _attr(key: str, value) -> dict:
    if isinstance(value, bool):
        v = {"boolValue": value}
    elif isinstance(value, int):
        v = {"intValue": str(value)}
    elif isinstance(value, float):
        v = {"doubleValue": value}
    else:
        v = {"stringValue": value if isinstance(value, str) else json.dumps(value)}
    return {"key": key, "value": v}


def _ns(t: float) -> str:
    return str(int(t * 1e9))


def _id(*parts, n: int) -> str:
    return hashlib.sha256("/".join(map(str, parts)).encode()).hexdigest()[:n]


def run_spans(events: list[dict], manifest: dict) -> list[dict]:
    """The spans of one run, in OTLP/JSON form."""
    start = next(e for e in events if e["type"] == "start")
    meta = next((e for e in events if e["type"] == "meta"), {})
    end = events[-1]
    key = (start["experiment"], start["arm"], start["scenario"], start["run"])
    trace_id = _id(*key, n=32)
    root_id = _id(*key, "root", n=16)
    score = score_run(events, manifest)

    def span(name, span_id, t0, t1, attrs, error=False):
        return {"traceId": trace_id, "spanId": span_id, "parentSpanId": root_id, "name": name,
                "kind": 1, "startTimeUnixNano": _ns(t0), "endTimeUnixNano": _ns(max(t0, t1)),
                "attributes": attrs, "status": {"code": 2 if error else 0}}

    spans = []
    previous = meta.get("t", start["t"])
    for i, e in enumerate(events):
        if e["type"] == "model_turn":
            prompt_tokens = (e["input_tokens"] + e["cache_read_input_tokens"]
                             + e["cache_creation_input_tokens"])
            spans.append(span("llm", _id(*key, i, n=16), previous, e["t"], [
                _attr("openinference.span.kind", "LLM"),
                _attr("llm.model_name", meta.get("model", "")),
                _attr("llm.token_count.prompt", prompt_tokens),
                _attr("llm.token_count.completion", e["output_tokens"]),
                _attr("llm.token_count.total", prompt_tokens + e["output_tokens"]),
                _attr("llm.token_count.prompt_details.cache_read", e["cache_read_input_tokens"]),
                _attr("output.value", e.get("text", "")),
            ]))
            previous = e["t"]
        elif e["type"] == "tool_call":
            spans.append(span(e["name"], _id(*key, i, n=16), e["t"] - e["latency_s"], e["t"], [
                _attr("openinference.span.kind", "TOOL"),
                _attr("tool.name", e["name"]),
                _attr("input.value", e["arguments"]),
                _attr("output.value", e["text"][:MAX_TEXT]),
                _attr("jaeger_eval.response_bytes", e["bytes"]),
            ], error=e["is_error"]))
            previous = e["t"]
        elif e["type"] == "verdict_call":
            spans.append(span("submit_verdict", _id(*key, i, n=16), e["t"], e["t"], [
                _attr("openinference.span.kind", "TOOL"),
                _attr("tool.name", "submit_verdict"),
                _attr("input.value", e["arguments"]),
            ], error=bool(e.get("error"))))

    root = {"traceId": trace_id, "spanId": root_id, "name": "agent.run", "kind": 1,
            "startTimeUnixNano": _ns(start["t"]), "endTimeUnixNano": _ns(end["t"]),
            "status": {"code": 0 if score.stop == "verdict" else 2},
            "attributes": [
                _attr("openinference.span.kind", "AGENT"),
                _attr("input.value", meta.get("prompt", "")),
                _attr("output.value", end.get("verdict") or ""),
                _attr("llm.model_name", meta.get("model", "")),
                _attr("jaeger_eval.experiment", start["experiment"]),
                _attr("jaeger_eval.arm", start["arm"]),
                _attr("jaeger_eval.scenario", start["scenario"]),
                _attr("jaeger_eval.run", start["run"]),
                _attr("jaeger_eval.tool_surface", meta.get("tool_surface", "full")),
                _attr("eval.stop", score.stop),
                _attr("eval.passed", score.passed),
                _attr("eval.grounded_pass", score.grounded_pass),
                _attr("eval.invalid_calls", score.invalid_calls),
                _attr("eval.mcp_calls", score.mcp_calls),
                _attr("eval.response_bytes", score.response_bytes),
            ]}
    if score.steps_to_locus_evidence is not None:
        root["attributes"].append(_attr("eval.steps_to_locus_evidence", score.steps_to_locus_evidence))
    if score.cost_usd is not None:
        root["attributes"].append(_attr("eval.cost_usd", round(score.cost_usd, 6)))
    return [root, *spans]


def export_experiment(run_root: Path, out: Path, scenarios_root: Path = SCENARIOS) -> int:
    """Write every complete run under run_root to out as OTLP/JSON Lines; returns the run count."""
    manifests: dict[str, dict] = {}
    runs = 0
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w") as f:
        for path in sorted(run_root.rglob("run-*.jsonl")):
            events = load_events(path)
            if not events or events[0]["type"] != "start" or events[-1]["type"] != "end":
                continue
            sc = events[0]["scenario"]
            if sc not in manifests:
                manifests[sc] = json.loads((scenarios_root / sc / "manifest.json").read_text())
            f.write(json.dumps(request(run_spans(events, manifests[sc]))) + "\n")
            runs += 1
    return runs


def request(spans: list[dict]) -> dict:
    """One OTLP ExportTraceServiceRequest holding the given spans."""
    return {"resourceSpans": [{
        "resource": {"attributes": [_attr("service.name", "jaeger-eval-agent")]},
        "scopeSpans": [{"scope": {"name": "jaeger_eval"}, "spans": spans}],
    }]}
