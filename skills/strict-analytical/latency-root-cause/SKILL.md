---
name: latency-root-cause
description: >-
  Locate the span where a slow request spent its time and the reason it waited,
  using the critical path rather than error status. Use when requests are slow,
  even if the traces also contain error spans.
license: Apache-2.0
allowed-tools: find_traces get_critical_path get_trace_topology get_trace_errors
---

# Latency Root Cause Analysis

## Procedure

Follow these steps in order.

1. Use `find_traces` (see the `jaeger-sql` skill) for the reported service,
   operation and time window. Note the slowest and the fastest trace.
2. Call `get_critical_path` on the slowest trace. A span can appear in several
   segments, so sum `self_time_us` per `span_id`. The span with the largest
   total is the *locus*.
3. Call `get_critical_path` on the fastest trace and find the same service and
   operation. Compare its self time with the locus's.
4. Decide the mechanism from how the locus behaves across traces:
   - its self time grows from the fastest to the slowest concurrent request,
     or it is a parent whose time is spread over many short waits:
     `resource_contention`;
   - it is similarly large in every trace: `slow_dependency`;
   - the slow and fast traces differ by failed or retried calls on the critical
     path: `downstream_errors_or_retries`.
5. Call `get_trace_errors` only to rule errors out: an error span with small
   self time, or off the critical path, does not explain latency.
6. If the locus's self time is about the same in the slowest and the fastest
   traces and nothing else stands out, report `no_anomaly`.
7. Report the locus (service, operation, span ID), the mechanism, and the span
   IDs from steps 2 and 3.
