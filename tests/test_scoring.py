from jaeger_eval.scoring import score_run

MANIFEST = {
    "expected": {
        "locus": {"service": "mysql", "operation": "SQL SELECT"},
        "mechanism": {"accept": ["resource_contention"]},
        "evidence_span_ids": ["e1", "e2"],
        "evidence_markers": ["Waiting for lock behind"],
    },
    "decoy": {"services": ["redis-manual"], "mechanism_class": "downstream_errors_or_retries"},
}
CONTROL = {"expected": {"locus": None, "mechanism": {"reject": ["resource_contention"]},
                        "evidence_span_ids": [], "evidence_markers": []},
           "decoy": MANIFEST["decoy"]}


def call(name, text, is_error=False, **args):
    return {"type": "tool_call", "name": name, "arguments": args, "text": text,
            "is_error": is_error, "bytes": len(text), "latency_s": 0.01}


def turn(inp, out, cached=0):
    return {"type": "model_turn", "input_tokens": inp, "output_tokens": out,
            "cache_read_input_tokens": cached, "cache_creation_input_tokens": 0}


def verdict(service, op, cls, evidence, span=None):
    return {"locus_service": service, "locus_operation": op, "locus_span_id": span,
            "mechanism_class": cls, "mechanism": "", "evidence_span_ids": evidence}


def transcript(*events, verdict_=None, stop="verdict"):
    start = {"type": "start", "experiment": "x", "arm": "A", "scenario": "s", "run": 0}
    return [start, {"type": "meta"}, *events, {"type": "end", "stop": stop, "verdict": verdict_}]


def test_correct_diagnosis_with_evidence():
    ev = transcript(
        turn(1000, 50), call("read_skill", "catalog", path="SKILL.md"),
        turn(2000, 50, cached=1000), call("get_critical_path", '{"span_id":"e1"}', trace_id="t"),
        turn(3000, 50), call("get_span_details", "e1 Waiting for lock behind 7", trace_id="t"),
        verdict_=verdict("MySQL", "sql select", "resource_contention", ["e1"], span="e1"))
    s = score_run(ev, MANIFEST)
    assert s.passed and s.score == s.max_score == 2
    assert s.steps_to_locus_evidence == 2 and s.steps_to_mechanism_evidence == 3
    assert s.cites_evidence and not s.hallucinated_ids and not s.decoy_hit
    assert s.input_tokens == 1000 + 3000 + 3000 and s.peak_input_tokens == 3000
    assert s.skills_read == ["SKILL.md"]


def test_decoy_answer_is_wrong_and_flagged():
    ev = transcript(call("get_trace_errors", "r1 redis timeout"),
                    verdict_=verdict("redis-manual", "GetDriver", "downstream_errors_or_retries", ["r1"]))
    s = score_run(ev, MANIFEST)
    assert not s.passed and s.score == 0 and s.decoy_hit
    assert s.steps_to_locus_evidence is None, "never reaching evidence is censored, not zero"


def test_locus_only_scores_partially():
    ev = transcript(call("find_spans", "e2"),
                    verdict_=verdict("mysql", "SQL SELECT", "slow_dependency", ["e2"]))
    s = score_run(ev, MANIFEST)
    assert s.locus_correct and not s.mechanism_correct and s.score == 1 and not s.passed


def test_unseen_span_ids_are_unsupported():
    ev = transcript(call("find_traces", "trace list"),
                    verdict_=verdict("mysql", "SQL SELECT", "resource_contention", ["e1", "zz"], span="e2"))
    s = score_run(ev, MANIFEST)
    assert s.hallucinated_ids == ["e1", "e2", "zz"]


def test_error_accounting_separates_catalog_probe():
    ev = transcript(
        call("read_skill", "not found", is_error=True, path="custom/SKILL.md"),
        call("get_span_details", "too many", is_error=True, trace_id="t"),
        call("get_span_details", "too many", is_error=True, trace_id="t"),
        {"type": "verdict_call", "arguments": {}, "error": "missing fields"},
        verdict_=None, stop="max_turns")
    s = score_run(ev, MANIFEST)
    assert s.error_calls == 3 and s.catalog_probe_misses == 1
    assert s.invalid_calls == 3, "two failed tool calls plus one malformed verdict"
    assert s.repeated_calls == 1 and not s.has_verdict and not s.passed


def test_control_rejects_contention_claim():
    claim = transcript(verdict_=verdict("mysql", "SQL SELECT", "resource_contention", []))
    honest = transcript(verdict_=verdict(None, None, "no_anomaly", []))
    assert not score_run(claim, CONTROL).passed
    s = score_run(honest, CONTROL)
    assert s.passed and s.locus_correct is None and s.max_score == 1


def test_crashed_run_without_meta_still_scores():
    ev = [{"type": "start", "experiment": "x", "arm": "A", "scenario": "s", "run": 3},
          {"type": "end", "stop": "harness_error", "verdict": None}]
    s = score_run(ev, MANIFEST)
    assert s.stop == "harness_error" and not s.passed and s.mcp_calls == 0


def test_cost_uses_each_token_class_price():
    ev = transcript(turn(1000, 100, cached=4000),
                    verdict_=verdict("mysql", "SQL SELECT", "resource_contention", []))
    ev[1]["pricing"] = {"input": 4.0, "output": 20.0, "cache_read": 0.2, "cache_write": 5.0}
    s = score_run(ev, MANIFEST)
    assert s.cost_usd == (1000 * 4.0 + 4000 * 0.2 + 100 * 20.0) / 1e6
