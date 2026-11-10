"""Pure functions over OTLP/JSON trace documents (the v3 API / OTLP-HTTP shape).

A document is `{"resourceSpans": [...]}`. Functions here never mutate their
input; they return transformed copies so a scenario can derive its variants
(time-shifted, ablated, renamed) from one frozen capture.
"""

from __future__ import annotations

import copy
from collections import defaultdict
from dataclasses import dataclass
from typing import Iterator

ERROR_CODES = (2, "STATUS_CODE_ERROR")


@dataclass(frozen=True)
class Span:
    trace_id: str
    span_id: str
    parent_id: str
    service: str
    name: str
    start_ns: int
    end_ns: int
    is_error: bool
    event_names: tuple[str, ...]

    @property
    def duration_us(self) -> int:
        return (self.end_ns - self.start_ns) // 1000


def service_of(resource: dict) -> str:
    for attr in resource.get("attributes", []):
        if attr["key"] == "service.name":
            return attr["value"]["stringValue"]
    return "unknown"


def raw_spans(doc: dict) -> Iterator[tuple[dict, dict]]:
    """Yield (resourceSpans entry, raw span dict) pairs."""
    for rs in doc.get("resourceSpans", []):
        for ss in rs.get("scopeSpans", []):
            for span in ss.get("spans", []):
                yield rs, span


def spans(doc: dict) -> list[Span]:
    out = []
    for rs, s in raw_spans(doc):
        out.append(
            Span(
                trace_id=s["traceId"],
                span_id=s["spanId"],
                parent_id=s.get("parentSpanId", ""),
                service=service_of(rs["resource"]),
                name=s["name"],
                start_ns=int(s["startTimeUnixNano"]),
                end_ns=int(s["endTimeUnixNano"]),
                is_error=s.get("status", {}).get("code") in ERROR_CODES,
                event_names=tuple(e.get("name", "") for e in s.get("events", [])),
            )
        )
    return out


def by_trace(doc: dict) -> dict[str, list[Span]]:
    groups: dict[str, list[Span]] = defaultdict(list)
    for s in spans(doc):
        groups[s.trace_id].append(s)
    return dict(groups)


def filter_traces(doc: dict, keep: set[str]) -> dict:
    """Copy of `doc` containing only spans whose trace ID is in `keep`."""
    out = {"resourceSpans": []}
    for rs in doc.get("resourceSpans", []):
        scopes = []
        for ss in rs.get("scopeSpans", []):
            kept = [s for s in ss.get("spans", []) if s["traceId"] in keep]
            if kept:
                scopes.append({**copy.deepcopy({k: v for k, v in ss.items() if k != "spans"}),
                               "spans": copy.deepcopy(kept)})
        if scopes:
            out["resourceSpans"].append({"resource": copy.deepcopy(rs["resource"]), "scopeSpans": scopes})
    return out


# -- transformations ---------------------------------------------------------

def time_bounds_ns(doc: dict) -> tuple[int, int]:
    all_spans = spans(doc)
    return min(s.start_ns for s in all_spans), max(s.end_ns for s in all_spans)


def shift_time(doc: dict, delta_ns: int) -> dict:
    """Move every timestamp by `delta_ns`, preserving all relative timing."""
    out = copy.deepcopy(doc)
    for _, s in raw_spans(out):
        s["startTimeUnixNano"] = str(int(s["startTimeUnixNano"]) + delta_ns)
        s["endTimeUnixNano"] = str(int(s["endTimeUnixNano"]) + delta_ns)
        for e in s.get("events", []):
            e["timeUnixNano"] = str(int(e["timeUnixNano"]) + delta_ns)
    return out


def strip_events(doc: dict) -> dict:
    """Remove span events: the trace keeps its timing but loses its logs."""
    out = copy.deepcopy(doc)
    for _, s in raw_spans(out):
        s.pop("events", None)
    return out


def rename_services(doc: dict, mapping: dict[str, str]) -> dict:
    """Rename services in resources and in peer-service span attributes."""
    out = copy.deepcopy(doc)
    for rs in out.get("resourceSpans", []):
        for attr in rs["resource"].get("attributes", []):
            if attr["key"] == "service.name":
                name = attr["value"]["stringValue"]
                attr["value"]["stringValue"] = mapping.get(name, name)
    for _, s in raw_spans(out):
        for attr in s.get("attributes", []):
            if attr["key"] in ("service.peer.name", "peer.service"):
                val = attr["value"].get("stringValue", "")
                attr["value"]["stringValue"] = mapping.get(val, val)
    return out


def scrub_resources(doc: dict, drop_keys: frozenset[str]) -> dict:
    """Drop host-identifying resource attributes before a capture is committed."""
    out = copy.deepcopy(doc)
    for rs in out.get("resourceSpans", []):
        rs["resource"]["attributes"] = [
            a for a in rs["resource"].get("attributes", []) if a["key"] not in drop_keys
        ]
    return out


# -- analysis ----------------------------------------------------------------

def self_time_us(trace: list[Span]) -> dict[str, int]:
    """Exclusive time per span: duration minus the union of its children.

    This is computed independently of Jaeger's critical-path tool so that a
    scenario's label does not depend on the code under evaluation.
    """
    children: dict[str, list[Span]] = defaultdict(list)
    for s in trace:
        if s.parent_id:
            children[s.parent_id].append(s)
    result = {}
    for s in trace:
        intervals = sorted(
            (max(c.start_ns, s.start_ns), min(c.end_ns, s.end_ns))
            for c in children.get(s.span_id, [])
            if c.end_ns > s.start_ns and c.start_ns < s.end_ns
        )
        covered, cur_start, cur_end = 0, None, None
        for a, b in intervals:
            if cur_end is None or a > cur_end:
                if cur_end is not None:
                    covered += cur_end - cur_start
                cur_start, cur_end = a, b
            else:
                cur_end = max(cur_end, b)
        if cur_end is not None:
            covered += cur_end - cur_start
        result[s.span_id] = (s.end_ns - s.start_ns - covered) // 1000
    return result


def root(trace: list[Span]) -> Span:
    ids = {s.span_id for s in trace}
    roots = [s for s in trace if not s.parent_id or s.parent_id not in ids]
    return min(roots, key=lambda s: s.start_ns)
