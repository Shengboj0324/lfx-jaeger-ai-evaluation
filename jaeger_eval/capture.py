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


def capture(disable_db_mutex: bool) -> tuple[dict, list[float]]:
    """Run one burst against HotROD and return its dispatch traces (scrubbed)."""
    with JaegerServer(), HotRod(disable_db_mutex) as hotrod:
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


def build(lock: dict, control: dict, lock_lat: list[float], control_lat: list[float]) -> None:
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

    ctl_traces = otlp.by_trace(control)
    control_manifest = {
        "scenario": "no_contention_control",
        "description": "Identical load without the mutex. SQL SELECT stays flat and time is spread "
                       "across frontend, route and mysql; a lock-contention diagnosis is unsupported.",
        "entry": ENTRY,
        "trace_ids": sorted(ctl_traces),
        "source": {**source, "hotrod_flags": ["--fix-disable-db-conn-mutex"]},
        "label": {k: label[k] for k in ("label_derived_from", "counterfactual",
                                        "sql_select_ms_with_mutex", "sql_select_ms_without_mutex")},
        "expected": {"locus": None, "mechanism": {"reject": ["resource_contention"]},
                     "evidence_span_ids": [], "evidence_markers": []},
        "decoy": decoy,
    }
    _write("no_contention_control", control, control_manifest)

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
    build(lock, control, lock_lat, control_lat)
    print("scenarios written to", SCENARIOS)
