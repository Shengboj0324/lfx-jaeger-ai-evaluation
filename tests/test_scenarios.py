"""Invariants of the committed fixtures: what makes each scenario a fair test."""

import pytest

from jaeger_eval import otlp
from jaeger_eval.capture import LOCK_EVENT, OBFUSCATION
from jaeger_eval.scenario import Scenario

NAMES = ["lock_contention", "lock_contention_ablated", "lock_contention_obfuscated",
         "route_pool_contention", "slow_db_query", "slow_db_query_obfuscated", "no_fault_control"]


@pytest.fixture(scope="module", params=NAMES)
def scenario(request):
    return Scenario.load(request.param)


def test_manifest_matches_traces(scenario):
    traces = otlp.by_trace(scenario.doc)
    assert set(traces) == scenario.trace_ids
    assert len(traces) == 8
    entry = scenario.manifest["entry"]
    assert all(otlp.root(t).service == entry["service"] and otlp.root(t).name == entry["operation"]
               for t in traces.values())


def test_no_host_identifying_attributes(scenario):
    keys = {a["key"] for rs in scenario.doc["resourceSpans"] for a in rs["resource"]["attributes"]}
    assert not keys & {"host.name", "os.description", "process.pid"}


def test_evidence_spans_are_slow_locus_spans(scenario):
    expected = scenario.manifest["expected"]
    spans = {s.span_id: s for s in otlp.spans(scenario.doc)}
    threshold = scenario.manifest["label"].get("evidence_threshold_us", 0)
    for sid in expected["evidence_span_ids"]:
        s = spans[sid]
        assert (s.service, s.name) == (expected["locus"]["service"], expected["locus"]["operation"])
        assert s.duration_us >= threshold


def test_lock_contention_is_adversarial():
    sc = Scenario.load("lock_contention")
    for trace in otlp.by_trace(sc.doc).values():
        errored = {s.service for s in trace if s.is_error}
        assert errored == {"redis-manual"}, "errors exist, but only on the decoy"
        assert not any(s.is_error for s in trace if s.service == "mysql")
    label = sc.manifest["label"]["slowest_trace"]
    assert label["critical_path_top_segment"]["span_id"] == label["top_self_time_span"]["span_id"]
    assert label["top_self_time_share"] > 0.5


def test_variants_differ_only_as_described():
    base = Scenario.load("lock_contention")
    ablated = Scenario.load("lock_contention_ablated")
    obf = Scenario.load("lock_contention_obfuscated")
    timing = lambda d: sorted((s.span_id, s.start_ns, s.end_ns) for s in otlp.spans(d))
    assert timing(base.doc) == timing(ablated.doc) == timing(obf.doc)
    assert not any(s.event_names for s in otlp.spans(ablated.doc))
    assert ablated.manifest["expected"]["mechanism"] is None
    services = {s.service for s in otlp.spans(obf.doc)}
    assert services == set(OBFUSCATION.values())
    assert obf.manifest["expected"]["locus"]["service"] == OBFUSCATION["mysql"]


def test_route_pool_scenario_has_no_lock_and_a_pool_counterfactual():
    sc = Scenario.load("route_pool_contention")
    sql = [s for s in otlp.spans(sc.doc) if s.name == "SQL SELECT"]
    assert sql and not any(e.startswith(LOCK_EVENT) for s in sql for e in s.event_names)
    label = sc.manifest["label"]
    assert label["max_concurrent_route_calls_pool_3"] == 3, "the pool caps concurrency"
    assert label["max_concurrent_route_calls_pool_64"] > 3
    assert min(label["frontend_self_time_ms_pool_3"]) > 10 * max(label["frontend_self_time_ms_pool_64"])
    assert max(label["client_latency_s_pool_64"]) < min(label["client_latency_s_pool_3"])
    # The tempting answer is the longest leaf span, which is not the cause.
    spans = otlp.spans(sc.doc)
    parents = {s.parent_id for s in spans}
    longest_leaf = max((s for s in spans if s.span_id not in parents), key=lambda s: s.duration_us)
    assert (longest_leaf.service, longest_leaf.name) == ("mysql", "SQL SELECT")


def test_slow_db_query_is_slow_but_not_contended():
    sc = Scenario.load("slow_db_query")
    control = Scenario.load("no_fault_control")
    sql = [s for s in otlp.spans(sc.doc) if s.name == "SQL SELECT"]
    base = [s for s in otlp.spans(control.doc) if s.name == "SQL SELECT"]
    assert len(sql) == len(base) == 8
    assert not any(e.startswith(LOCK_EVENT) for s in sql + base for e in s.event_names)
    assert min(s.duration_us for s in sql) > 3 * max(s.duration_us for s in base)
    # Uniformly slow, not a staircase: the slowest is within 10% of the fastest.
    durations = sorted(s.duration_us for s in sql)
    assert durations[-1] < 1.1 * durations[0]
    assert sc.manifest["label"]["max_concurrent_sql_select"] == 8
    assert sc.manifest["expected"]["mechanism"] == {"accept": ["slow_dependency"]}


def test_no_fault_control_labels_no_cause():
    sc = Scenario.load("no_fault_control")
    assert sc.manifest["expected"]["locus"] is None
    assert set(sc.manifest["expected"]["mechanism"]["accept"]) == {"no_anomaly",
                                                                   "insufficient_evidence"}
    assert sc.manifest["source"]["hotrod_flags"] == ["--fix-disable-db-conn-mutex",
                                                     "--fix-route-worker-pool-size=64"]
    roots = [otlp.root(t).duration_us for t in otlp.by_trace(sc.doc).values()]
    assert max(roots) < 2 * min(roots), "no request stands out"


def test_prepared_window_covers_shifted_traces():
    sc = Scenario.load("lock_contention")
    doc, t0, t1 = sc.prepared(now_ns=2_000_000_000 * 10**9)
    start, end = otlp.time_bounds_ns(doc)
    assert end == 2_000_000_000 * 10**9 - 60 * 10**9
    assert t0 < t1 and "`GET /dispatch` requests to the `frontend` service" in sc.prompt(t0, t1)
