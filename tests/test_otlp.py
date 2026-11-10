from jaeger_eval import otlp

MS = 1_000_000


def _span(sid, parent, name, start_ms, end_ms, events=()):
    return {"traceId": "t" * 32, "spanId": sid, "parentSpanId": parent, "name": name,
            "startTimeUnixNano": str(start_ms * MS), "endTimeUnixNano": str(end_ms * MS),
            "events": [{"name": e, "timeUnixNano": str(start_ms * MS)} for e in events],
            "attributes": [{"key": "service.peer.name", "value": {"stringValue": "db"}}]}


def _doc():
    # root [0,100] has children a [10,40] and b [30,60] (overlapping) and c [80,90].
    return {"resourceSpans": [
        {"resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "api"}},
                                     {"key": "host.name", "value": {"stringValue": "laptop"}}]},
         "scopeSpans": [{"spans": [_span("root", "", "GET /", 0, 100),
                                   _span("a", "root", "q", 10, 40, events=("wait",))]}]},
        {"resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "db"}}]},
         "scopeSpans": [{"spans": [_span("b", "root", "q", 30, 60), _span("c", "root", "q", 80, 90)]}]},
    ]}


def test_self_time_subtracts_union_of_children():
    trace = otlp.by_trace(_doc())["t" * 32]
    st = otlp.self_time_us(trace)
    # union of children = [10,60] + [80,90] = 60 ms, so root keeps 40 ms
    assert st["root"] == 40_000
    assert st["a"] == 30_000 and st["c"] == 10_000


def test_shift_time_preserves_relative_timing():
    doc = _doc()
    shifted = otlp.shift_time(doc, 5 * MS)
    before = {s.span_id: (s.start_ns, s.end_ns) for s in otlp.spans(doc)}
    after = {s.span_id: (s.start_ns, s.end_ns) for s in otlp.spans(shifted)}
    assert all(after[k] == (a + 5 * MS, b + 5 * MS) for k, (a, b) in before.items())
    assert otlp.spans(doc)[0].start_ns == 0, "input must not be mutated"


def test_strip_events_and_rename_services():
    doc = otlp.rename_services(otlp.strip_events(_doc()), {"db": "store"})
    assert all(not s.event_names for s in otlp.spans(doc))
    assert {s.service for s in otlp.spans(doc)} == {"api", "store"}
    peer = doc["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["attributes"][0]
    assert peer["value"]["stringValue"] == "store"


def test_scrub_and_filter():
    doc = otlp.scrub_resources(_doc(), frozenset({"host.name"}))
    keys = {a["key"] for rs in doc["resourceSpans"] for a in rs["resource"]["attributes"]}
    assert "host.name" not in keys
    assert otlp.filter_traces(doc, {"x" * 32}) == {"resourceSpans": []}


def test_root_is_earliest_parentless_span():
    trace = otlp.by_trace(_doc())["t" * 32]
    assert otlp.root(trace).span_id == "root"
