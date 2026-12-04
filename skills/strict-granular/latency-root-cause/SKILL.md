---
name: latency-root-cause
description: >-
  Locate the span where a slow request spent its time and the reason it waited,
  from span durations and span details rather than error status. Use when
  requests are slow, even if the traces also contain error spans.
license: Apache-2.0
allowed-tools: find_traces find_spans get_span_details
---

# Latency Root Cause Analysis

## Procedure

Follow these steps in order.

1. Use `find_traces` (see the `jaeger-sql` skill) for the reported service,
   operation and time window. Note the slowest and the fastest trace.
2. Use `find_spans` for all spans of the slowest trace. List them by duration.
3. Call `get_span_details` on the longest spans to read their parent span IDs.
   A span's own time is its duration minus the time covered by its children.
   The span with the largest own time is the *locus*.
4. Use `find_spans` for the locus's service and operation across the window,
   and compare its duration in every trace.
5. Call `get_span_details` on the locus span and read its events and
   attributes: lock or queue messages, retries, pool exhaustion.
6. Decide the mechanism:
   - its duration grows across concurrent requests, or its events show waiting
     for a lock, queue or pool: `resource_contention`;
   - it is similarly long in every trace, and the spans overlap in time:
     `slow_dependency`;
   - failed or retried calls account for the difference:
     `downstream_errors_or_retries`.
7. Error spans with short durations do not explain latency.
8. If no span's own time stands out against the fastest trace, report
   `no_anomaly`.
9. Report the locus (service, operation, span ID), the mechanism, and the span
   IDs from steps 3 to 5.
