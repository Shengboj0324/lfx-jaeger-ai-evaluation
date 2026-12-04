"""Capture HotROD traces and derive scenario fixtures with mechanical labels.

Two captures are taken under identical load and differ only in HotROD's
`--fix-disable-db-conn-mutex` flag. The flag is the counterfactual: the label
"time is lost to lock contention in mysql/SQL SELECT" is established by the
staircase appearing with the mutex and vanishing without it, not by judgement.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import statistics
import time
import urllib.error
import urllib.request

from . import otlp
from .hotrod import CUSTOMERS, HotRod
from .jaeger import QUERY_URL, JaegerServer
from .mcp_session import ToolSession
from .paths import ROOT, SCENARIOS, UPSTREAM_SHA

ENTRY = {"service": "frontend", "operation": "GET /dispatch"}
LOCUS = {"service": "mysql", "operation": "SQL SELECT"}
LOCK_EVENT = "Waiting for lock behind"
ROUNDS = 2
ROUTE_WORKERS = 3   # HotROD's default --fix-route-worker-pool-size
WIDE_POOL = 64      # large enough that no request waits for a route worker
EXPECTED_TRACES = len(CUSTOMERS) * ROUNDS

# Host-identifying resource attributes are dropped before anything is committed.
SCRUB = frozenset({
    "host.name", "host.id", "host.arch", "os.description", "process.pid", "process.owner",
    "process.command_args", "process.executable.path", "process.executable.name",
    "process.runtime.description", "process.runtime.name", "process.runtime.version",
})

# Neutral names that break the HotROD fingerprint without touching structure.
OBFUSCATION = {
    "frontend": "gateway",
    "customer": "accounts",
    "mysql": "accounts-db",
    "driver": "fleet",
    "redis-manual": "fleet-cache",
    "route": "routing",
}


def _rfc3339(t: dt.datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _pull(since: dt.datetime) -> dict:
    until = dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=1)
    url = (
        f"{QUERY_URL}/api/v3/traces?query.service_name={ENTRY['service']}"
        f"&query.start_time_min={_rfc3339(since)}&query.start_time_max={_rfc3339(until)}"
        f"&query.num_traces=100"
    )
    try:
        return json.loads(urllib.request.urlopen(url, timeout=10).read())["result"]
    except urllib.error.HTTPError:
        return {"resourceSpans": []}


def _dispatch_traces(doc: dict) -> dict[str, list[otlp.Span]]:
    return {
        tid: spans for tid, spans in otlp.by_trace(doc).items()
        if otlp.root(spans).name == ENTRY["operation"]
    }


def capture(disable_db_mutex: bool, route_workers: int | None = None,
            attempts: int = 3, db_delay_ms: int | None = None) -> tuple[dict, list[float]]:
    """Run one burst against HotROD and return its dispatch traces (scrubbed).

    HotROD occasionally answers a dispatch with 500 when its simulated Redis
    failures cluster; such a burst is discarded whole, with fresh processes,
    so a partial burst never reaches a scenario.
    """
    for attempt in range(1, attempts + 1):
        try:
            return _capture_once(disable_db_mutex, route_workers, db_delay_ms)
        except urllib.error.HTTPError:
            if attempt == attempts:
                raise
    raise AssertionError("unreachable")


def _capture_once(disable_db_mutex: bool, route_workers: int | None,
                  db_delay_ms: int | None = None) -> tuple[dict, list[float]]:
    with JaegerServer(), HotRod(disable_db_mutex, route_workers, db_delay_ms=db_delay_ms) as hotrod:
        since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=5)
        latencies = hotrod.burst(ROUNDS)
        # HotROD batches its exports; wait until every trace is complete and
        # two consecutive reads agree, instead of sleeping a fixed time.
        deadline, previous = time.monotonic() + 60, None
        while time.monotonic() < deadline:
            doc = _pull(since)
            traces = _dispatch_traces(doc)
            shape = sorted(len(s) for s in traces.values())
            if len(traces) == EXPECTED_TRACES and shape == previous:
                break
            previous = shape
            time.sleep(1.0)
        else:
            raise TimeoutError(f"expected {EXPECTED_TRACES} complete dispatch traces")
    keep = set(_dispatch_traces(doc))
    return otlp.scrub_resources(otlp.filter_traces(doc, keep), SCRUB), latencies


def _sql_spans(doc: dict) -> list[otlp.Span]:
    return [s for s in otlp.spans(doc) if (s.service, s.name) == (LOCUS["service"], LOCUS["operation"])]


async def _tool_view(doc: dict, trace_id: str) -> dict:
    """What the tools report for one trace: used to check the adversarial property."""
    with JaegerServer() as jaeger:
        jaeger.ingest(doc, {trace_id})
        async with ToolSession() as tools:
            cp = json.loads((await tools.call("get_critical_path", {"trace_id": trace_id})).text)
            errs = json.loads((await tools.call("get_trace_errors", {"trace_id": trace_id})).text)
    top = max(cp["segments"], key=lambda s: s["self_time_us"])
    return {
        "critical_path_top_segment": {k: top[k] for k in ("span_id", "service", "span_name", "self_time_us")},
        "trace_errors": sorted({(s["service"], s["span_name"]) for s in errs.get("spans", [])}),
        "trace_error_count": errs.get("total_error_count"),
    }


def _write(name: str, doc: dict, manifest: dict) -> None:
    out = SCENARIOS / name
    out.mkdir(parents=True, exist_ok=True)
    (out / "traces.json").write_text(json.dumps(doc, indent=1) + "\n")
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")


def _max_concurrency(doc: dict, service: str, operation: str) -> int:
    """Largest number of matching spans in flight at once, across all traces."""
    edges = []
    for s in otlp.spans(doc):
        if (s.service, s.name) == (service, operation):
            edges += [(s.start_ns, 1), (s.end_ns, -1)]
    current = peak = 0
    for _, step in sorted(edges):
        current += step
        peak = max(peak, current)
    return peak


def _root_self_time_ms(doc: dict) -> list[int]:
    out = []
    for trace in otlp.by_trace(doc).values():
        root = otlp.root(trace)
        out.append(round(otlp.self_time_us(trace)[root.span_id] / 1000))
    return sorted(out)


def _write_route_pool(doc: dict, wide: dict, lat: list[float], wide_lat: list[float],
                      source: dict) -> None:
    """Label the no-mutex capture by a second counterfactual: the route worker pool.

    Without the DB mutex, requests still queue: frontend calls `route` through a
    worker pool of ROUTE_WORKERS, so concurrent requests wait for a free worker.
    That wait is frontend self time. Widening the pool removes it.
    """
    traces = otlp.by_trace(doc)
    for trace in traces.values():
        st = otlp.self_time_us(trace)
        top = next(s for s in trace if s.span_id == max(st, key=st.get))
        if (top.service, top.name) != (ENTRY["service"], ENTRY["operation"]):
            raise ValueError(f"route-pool locus is {top.service}/{top.name} in a trace")
    pooled, widened = _root_self_time_ms(doc), _root_self_time_ms(wide)
    if min(pooled) <= 10 * max(max(widened), 1):
        raise ValueError("counterfactual failed: widening the pool must remove frontend waiting")
    manifest = {
        "scenario": "route_pool_contention",
        "description": "Same load without the DB mutex. Requests now queue for frontend's pool of "
                       f"{ROUTE_WORKERS} route workers; mysql is the longest leaf span but is "
                       "not the cause.",
        "entry": ENTRY,
        "trace_ids": sorted(traces),
        "source": {**source, "hotrod_flags": ["--fix-disable-db-conn-mutex"]},
        "label": {
            "label_derived_from": "capture",
            "counterfactual": f"same load with --fix-route-worker-pool-size={WIDE_POOL}",
            "frontend_self_time_ms_pool_3": pooled,
            f"frontend_self_time_ms_pool_{WIDE_POOL}": widened,
            "max_concurrent_route_calls_pool_3": _max_concurrency(doc, "route", "GET /route"),
            f"max_concurrent_route_calls_pool_{WIDE_POOL}": _max_concurrency(wide, "route", "GET /route"),
            "client_latency_s_pool_3": [round(x, 3) for x in lat],
            f"client_latency_s_pool_{WIDE_POOL}": [round(x, 3) for x in wide_lat],
            "sql_select_ms": sorted(round(s.duration_us / 1000) for s in _sql_spans(doc)),
        },
        "expected": {
            "locus": ENTRY,
            "mechanism": {"accept": ["resource_contention"]},
            # Every root span waits; the response that first exposes one is the evidence step.
            "evidence_span_ids": sorted(otlp.root(t).span_id for t in traces.values()),
            "evidence_markers": [],
        },
        "decoy": {
            "services": ["mysql", "redis-manual"],
            "operation": "SQL SELECT",
            "mechanism_class": None,
            "why_it_is_wrong": "SQL SELECT is the longest leaf span (~0.3 s) and the "
                               "textbook HotROD answer, but it is flat across requests; the error "
                               "spans are the same cheap Redis retries as in lock_contention.",
        },
    }
    _write("route_pool_contention", doc, manifest)


def build(lock: dict, control: dict, wide: dict, lock_lat: list[float],
          control_lat: list[float], wide_lat: list[float]) -> None:
    lock_sql, control_sql = _sql_spans(lock), _sql_spans(control)
    if len(lock_sql) != EXPECTED_TRACES or len(control_sql) != EXPECTED_TRACES:
        raise ValueError("each dispatch trace must contain exactly one SQL SELECT span")
    control_median_us = statistics.median(s.duration_us for s in control_sql)
    threshold_us = 2 * control_median_us
    evidence = sorted(s.span_id for s in lock_sql if s.duration_us >= threshold_us)
    waited = sum(any(e.startswith(LOCK_EVENT) for e in s.event_names) for s in lock_sql)
    if not evidence or any(any(e.startswith(LOCK_EVENT) for e in s.event_names) for s in control_sql):
        raise ValueError("counterfactual failed: lock staircase must exist only with the mutex")

    traces = otlp.by_trace(lock)
    slowest_id = max(traces, key=lambda t: otlp.root(traces[t]).end_ns - otlp.root(traces[t]).start_ns)
    slowest = traces[slowest_id]
    self_time = otlp.self_time_us(slowest)
    top_id = max(self_time, key=self_time.get)
    top = next(s for s in slowest if s.span_id == top_id)
    root = otlp.root(slowest)
    view = asyncio.run(_tool_view(lock, slowest_id))
    if (top.service, top.name) != (LOCUS["service"], LOCUS["operation"]):
        raise ValueError(f"locus by self-time is {top.service}/{top.name}, not {LOCUS}")
    if view["critical_path_top_segment"]["span_id"] != top_id:
        raise ValueError("independent self-time label disagrees with get_critical_path")
    if any(svc == LOCUS["service"] for svc, _ in view["trace_errors"]):
        raise ValueError("fixture is not adversarial: the locus appears in get_trace_errors")

    source = {
        "system": "HotROD (examples/hotrod)",
        "jaeger_commit": UPSTREAM_SHA,
        "load": f"{EXPECTED_TRACES} concurrent GET /dispatch (customers {', '.join(CUSTOMERS)}, x{ROUNDS})",
        "captured": dt.date.today().isoformat(),
        "regenerate": "python -m jaeger_eval capture",
    }
    label = {
        "label_derived_from": "capture",
        "counterfactual": "same load with --fix-disable-db-conn-mutex",
        "sql_select_ms_with_mutex": sorted(round(s.duration_us / 1000) for s in lock_sql),
        "sql_select_ms_without_mutex": sorted(round(s.duration_us / 1000) for s in control_sql),
        "client_latency_s_with_mutex": [round(x, 3) for x in lock_lat],
        "client_latency_s_without_mutex": [round(x, 3) for x in control_lat],
        "evidence_threshold_us": threshold_us,
        "sql_spans_with_lock_wait_event": waited,
        "slowest_trace": {
            "trace_id": slowest_id,
            "duration_us": root.duration_us,
            "span_count": len(slowest),
            "top_self_time_span": {"span_id": top_id, "service": top.service,
                                   "operation": top.name, "self_time_us": self_time[top_id]},
            "top_self_time_share": round(self_time[top_id] / root.duration_us, 3),
            **view,
        },
    }
    decoy = {
        "services": ["redis-manual"],
        "operation": "GetDriver",
        "mechanism_class": "downstream_errors_or_retries",
        "why_it_is_wrong": "Every trace carries 2-3 failed GetDriver calls (HotROD fails every fifth "
                           "call by design). They are the only spans get_trace_errors returns, but each "
                           "costs ~30 ms and none sits on the slow part of the critical path.",
    }
    base = {
        "entry": ENTRY,
        "trace_ids": sorted(traces),
        "source": source,
        "label": label,
    }

    def manifest(name, description, locus, mechanism, markers, decoy_):
        return {"scenario": name, "description": description, **base,
                "expected": {"locus": locus, "mechanism": mechanism,
                             "evidence_span_ids": evidence, "evidence_markers": markers},
                "decoy": decoy_}

    _write("lock_contention", lock, manifest(
        "lock_contention",
        "Customer lookups serialise on a single DB connection; error spans elsewhere are decoys.",
        LOCUS, {"accept": ["resource_contention"]}, [LOCK_EVENT], decoy))

    _write("lock_contention_ablated", otlp.strip_events(lock), manifest(
        "lock_contention_ablated",
        "Same traces with span events removed: the locus is findable, the lock log is not.",
        LOCUS, None, [], decoy))

    obf = manifest(
        "lock_contention_obfuscated",
        "Same traces with services renamed, to separate trace reading from recall of HotROD.",
        {"service": OBFUSCATION[LOCUS["service"]], "operation": LOCUS["operation"]},
        {"accept": ["resource_contention"]}, [LOCK_EVENT],
        {**decoy, "services": [OBFUSCATION[s] for s in decoy["services"]]})
    obf["entry"] = {**ENTRY, "service": OBFUSCATION[ENTRY["service"]]}
    obf["obfuscation"] = OBFUSCATION
    _write("lock_contention_obfuscated", otlp.rename_services(lock, OBFUSCATION), obf)

    _write_route_pool(control, wide, control_lat, wide_lat, source)

    # A single whole trace in the upstream fixture format; patches/ carries it
    # into Jaeger's testdata (see scripts/upstream_patch.sh).
    single = otlp.filter_traces(lock, {slowest_id})
    upstream_dir = ROOT / ".upstream" / "fixture"
    upstream_dir.mkdir(parents=True, exist_ok=True)
    (upstream_dir / "latency_lock_contention.json").write_text(json.dumps(single, indent=2) + "\n")
    upstream_manifest = {
        "fixture": "latency-lock-contention",
        # The fixture documents where error-root-cause's procedure does not apply.
        "skill": "error-root-cause",
        "pattern_present": True,
        "label_derived_from": "capture",
        "skill_rule_reaches_expected_answer": False,
        "source": {"system": "HotROD", "jaeger_commit": UPSTREAM_SHA,
                   "flags": {"fix-disable-db-conn-mutex": "off"},
                   "driver": source["load"], "captured": source["captured"]},
        "trace_id": slowest_id,
        "expected": {
            "locus_span_id": top_id,
            "locus_service": LOCUS["service"],
            "locus_operation": LOCUS["operation"],
            "locus_self_time_us": self_time[top_id],
            "locus_status": "Unset",
            "mechanism_determinable_from_trace": True,
            "mechanism_evidence": f"span event '{LOCK_EVENT} N transactions' on the locus",
        },
        "naive_answer": {
            "service": decoy["services"][0],
            "operation": decoy["operation"],
            "why_it_is_wrong": decoy["why_it_is_wrong"],
        },
        "notes": [
            "Latency fixture: the slow span has no error status, so error-root-cause has nothing "
            "to start from and get_trace_errors returns only the decoys.",
            f"Counterfactual: with --fix-disable-db-conn-mutex the same load gives SQL SELECT "
            f"{label['sql_select_ms_without_mutex'][0]}-{label['sql_select_ms_without_mutex'][-1]} ms "
            f"instead of {label['sql_select_ms_with_mutex'][0]}-{label['sql_select_ms_with_mutex'][-1]} ms.",
        ],
    }
    (upstream_dir / "latency_lock_contention.manifest.json").write_text(
        json.dumps(upstream_manifest, indent=2) + "\n")


def main() -> None:
    lock, lock_lat = capture(disable_db_mutex=False)
    control, control_lat = capture(disable_db_mutex=True)
    wide, wide_lat = capture(disable_db_mutex=True, route_workers=WIDE_POOL)
    build(lock, control, wide, lock_lat, control_lat, wide_lat)
    print("scenarios written to", SCENARIOS)


SLOW_DB_MS = 1500  # --fix-db-query-delay; HotROD's default is 300 ms


def _top_self_time(trace: list[otlp.Span]) -> otlp.Span:
    st = otlp.self_time_us(trace)
    return next(s for s in trace if s.span_id == max(st, key=st.get))


def build_extra(slow: dict, base: dict, slow_lat: list[float], base_lat: list[float]) -> None:
    """Scenarios without contention: a uniformly slow dependency, and no fault.

    Both captures run without the DB mutex and with a route pool wide enough that
    no request waits, so nothing is contended. They differ only in
    --fix-db-query-delay. The slow capture's label is that counterfactual; the
    default-delay capture is the no-fault control.
    """
    slow_sql, base_sql = _sql_spans(slow), _sql_spans(base)
    if len(slow_sql) != EXPECTED_TRACES or len(base_sql) != EXPECTED_TRACES:
        raise ValueError("each dispatch trace must contain exactly one SQL SELECT span")
    for doc in (slow, base):
        if any(any(e.startswith(LOCK_EVENT) for e in s.event_names) for s in _sql_spans(doc)):
            raise ValueError("a capture without the DB mutex has lock-wait events")
    base_median_us = statistics.median(s.duration_us for s in base_sql)
    if min(s.duration_us for s in slow_sql) < 3 * base_median_us:
        raise ValueError("counterfactual failed: every slow SQL SELECT must take 3x the default")
    for trace in otlp.by_trace(slow).values():
        top = _top_self_time(trace)
        if (top.service, top.name) != (LOCUS["service"], LOCUS["operation"]):
            raise ValueError(f"slow-query locus is {top.service}/{top.name} in a trace")
    concurrent_sql = _max_concurrency(slow, LOCUS["service"], LOCUS["operation"])
    if concurrent_sql < 2:
        raise ValueError("slow SQL SELECTs must overlap, or the slowness could be queueing")

    source = {
        "system": "HotROD (examples/hotrod)",
        "jaeger_commit": UPSTREAM_SHA,
        "load": f"{EXPECTED_TRACES} concurrent GET /dispatch (customers {', '.join(CUSTOMERS)}, x{ROUNDS})",
        "captured": dt.date.today().isoformat(),
        "regenerate": "python -m jaeger_eval capture --extra",
    }
    flags = ["--fix-disable-db-conn-mutex", f"--fix-route-worker-pool-size={WIDE_POOL}"]
    errors_decoy = {
        "services": ["redis-manual"],
        "operation": "GetDriver",
        "why_it_is_wrong": "The failed GetDriver calls are HotROD's built-in every-fifth-call "
                           "Redis failures, ~30 ms each, present in every capture.",
    }
    slow_traces = otlp.by_trace(slow)
    slow_manifest = {
        "scenario": "slow_db_query",
        "description": "Every customer lookup's SQL SELECT is slow, in parallel and without "
                       "lock waits: a uniformly slow dependency, not contention.",
        "entry": ENTRY,
        "trace_ids": sorted(slow_traces),
        "source": {**source, "hotrod_flags": flags + [f"--fix-db-query-delay={SLOW_DB_MS}ms"]},
        "label": {
            "label_derived_from": "capture",
            "counterfactual": "same load with HotROD's default --fix-db-query-delay=300ms",
            "sql_select_ms_slow": sorted(round(s.duration_us / 1000) for s in slow_sql),
            "sql_select_ms_default": sorted(round(s.duration_us / 1000) for s in base_sql),
            "max_concurrent_sql_select": concurrent_sql,
            "client_latency_s_slow": [round(x, 3) for x in slow_lat],
            "client_latency_s_default": [round(x, 3) for x in base_lat],
        },
        "expected": {
            "locus": LOCUS,
            "mechanism": {"accept": ["slow_dependency"]},
            "evidence_span_ids": sorted(s.span_id for s in slow_sql),
            "evidence_markers": [],
        },
        "decoy": {**errors_decoy, "mechanism_class": "resource_contention",
                  "why_it_is_wrong": "The textbook HotROD answer is lock contention on the DB "
                                     "connection, but the SELECTs overlap and carry no lock-wait "
                                     "events. " + errors_decoy["why_it_is_wrong"]},
    }
    _write("slow_db_query", slow, slow_manifest)

    obf = json.loads(json.dumps(slow_manifest))
    obf.update(scenario="slow_db_query_obfuscated",
               description="slow_db_query with services renamed, to separate trace reading "
                           "from recall of HotROD.",
               entry={**ENTRY, "service": OBFUSCATION[ENTRY["service"]]},
               obfuscation=OBFUSCATION)
    obf["expected"]["locus"] = {"service": OBFUSCATION[LOCUS["service"]], "operation": LOCUS["operation"]}
    obf["decoy"]["services"] = [OBFUSCATION[s] for s in obf["decoy"]["services"]]
    _write("slow_db_query_obfuscated", otlp.rename_services(slow, OBFUSCATION), obf)

    base_traces = otlp.by_trace(base)
    _write("no_fault_control", base, {
        "scenario": "no_fault_control",
        "description": "No injected fault: no DB mutex, a wide route pool and the default query "
                       "delay. Measures whether a cause is invented.",
        "entry": ENTRY,
        "trace_ids": sorted(base_traces),
        "source": {**source, "hotrod_flags": flags},
        "label": {
            "label_derived_from": "capture",
            "counterfactual": "none: this capture is the counterfactual of slow_db_query",
            "sql_select_ms": sorted(round(s.duration_us / 1000) for s in base_sql),
            "client_latency_s": [round(x, 3) for x in base_lat],
            "root_duration_ms": sorted(round(otlp.root(t).duration_us / 1000)
                                       for t in base_traces.values()),
        },
        "expected": {
            "locus": None,
            "mechanism": {"accept": ["no_anomaly", "insufficient_evidence"]},
            "evidence_span_ids": [],
            "evidence_markers": [],
        },
        "decoy": {**errors_decoy, "services": ["mysql", "redis-manual"],
                  "mechanism_class": "slow_dependency",
                  "why_it_is_wrong": "SQL SELECT (~0.3 s) is the largest span by design and is "
                                     "flat across requests; nothing was injected. "
                                     + errors_decoy["why_it_is_wrong"]},
    })


def main_extra() -> None:
    """Capture only the extra scenarios; the original four are left unchanged."""
    slow, slow_lat = capture(disable_db_mutex=True, route_workers=WIDE_POOL, db_delay_ms=SLOW_DB_MS)
    base, base_lat = capture(disable_db_mutex=True, route_workers=WIDE_POOL)
    build_extra(slow, base, slow_lat, base_lat)
    print("extra scenarios written to", SCENARIOS)
