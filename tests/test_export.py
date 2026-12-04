"""OTLP/JSON export of a run: one trace, OpenInference span kinds, scores on the root."""

from jaeger_eval.export import run_spans
from tests.test_scoring import MANIFEST, call, transcript, turn, verdict


def _attrs(span):
    return {a["key"]: next(iter(a["value"].values())) for a in span["attributes"]}


def test_run_becomes_one_trace_with_agent_llm_and_tool_spans():
    events = transcript(turn(1000, 50), call("get_span_details", '{"span_id":"e1"}'),
                        turn(2000, 60), call("get_trace_errors", "boom", True),
                        verdict_=verdict("mysql", "SQL SELECT", "resource_contention", ["e1"], span="e1"))
    for k, e in enumerate(events):
        e["t"] = 100.0 + k
    events[1].update(model="m", prompt="why slow?")
    spans = run_spans(events, MANIFEST)
    root, rest = spans[0], spans[1:]
    assert len({s["traceId"] for s in spans}) == 1 and len(root["traceId"]) == 32
    assert all(s["parentSpanId"] == root["spanId"] for s in rest)
    kinds = [_attrs(s)["openinference.span.kind"] for s in spans]
    assert kinds == ["AGENT", "LLM", "TOOL", "LLM", "TOOL"]
    assert rest[3]["status"]["code"] == 2, "a failed tool call is an error span"
    attrs = _attrs(root)
    assert attrs["eval.passed"] is True and attrs["eval.grounded_pass"] is True
    assert attrs["llm.model_name"] == "m" and attrs["input.value"] == "why slow?"
    assert _attrs(rest[0])["llm.token_count.completion"] == "50"
    assert all(int(s["endTimeUnixNano"]) >= int(s["startTimeUnixNano"]) for s in spans)


def test_export_writes_one_request_per_run(tmp_path):
    import json

    from jaeger_eval.export import export_experiment
    scen = tmp_path / "scenarios" / "s"
    scen.mkdir(parents=True)
    (scen / "manifest.json").write_text(json.dumps(MANIFEST))
    for run in range(2):
        events = transcript(turn(10, 5), verdict_=verdict("mysql", "SQL SELECT", "resource_contention", []))
        for k, e in enumerate(events):
            e["t"] = 1.0 + k
            e.update(experiment="x", arm="a", scenario="s", run=run)
        d = tmp_path / "runs" / "a" / "s"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"run-{run:03d}.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
    (tmp_path / "runs" / "a" / "s" / "run-009.jsonl").write_text(json.dumps(events[0]) + "\n")
    out = tmp_path / "out.otlp.jsonl"
    assert export_experiment(tmp_path / "runs", out, tmp_path / "scenarios") == 2, "partial runs skipped"
    lines = [json.loads(line) for line in out.read_text().splitlines()]
    assert len(lines) == 2
    ids = {s["traceId"] for doc in lines for s in doc["resourceSpans"][0]["scopeSpans"][0]["spans"]}
    assert len(ids) == 2, "each run is its own trace"
