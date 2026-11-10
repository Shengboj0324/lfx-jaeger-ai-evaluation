---
name: latency-root-cause
description: >-
  Locate the span where a slow request spent its time and the reason it waited,
  using the critical path rather than error status. Use when requests are slow,
  even if the traces also contain error spans.
license: Apache-2.0
allowed-tools: find_traces get_critical_path get_span_details get_trace_errors
---

# Latency Root Cause Analysis

## When this applies

The user reports slow requests. Slowness is a property of time, not of status:
the span that consumed the time usually has no error status, so error tooling
does not lead to it.

## Procedure

1. Use `find_traces` for the reported service, operation and time window, and
   take the slowest traces. Compare a slow trace with a fast one from the same
   window when both exist.
2. Use `get_critical_path` on the slowest trace. A span can appear in several
   segments, so sum `self_time_us` per `span_id` first. The span with the
   largest total self time is the *locus*. Many short segments of one span
   usually mean it is waiting between calls.
3. Use `get_span_details` on the locus span. Read its events and attributes for
   why it waited: lock or queue messages, retries, pool exhaustion, or a
   remote call that did not return.
4. Check that the locus explains the slowness: its self time should account
   for most of the gap between slow and fast traces. If several traces are
   slow, check whether the locus duration grows across concurrent requests,
   which indicates contention for a shared resource.
5. Report the locus (service, operation, span ID), the mechanism, and the
   span IDs you relied on.

## Gotchas

- Error spans that are off the critical path, or whose self time is small, do
  not explain latency. A trace can contain failed and retried calls that cost
  milliseconds while the request is slow for another reason.
- A span's total duration includes its children; only self time on the
  critical path is time the span itself spent.
- The longest single segment is not necessarily the locus: a request that
  waits repeatedly, for example for a worker pool, accumulates its time in
  many small segments.
- If no segment stands out and no span carries evidence of waiting, say that
  the traces do not support a single cause rather than naming one.
