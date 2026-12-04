---
name: latency-root-cause
description: >-
  Explain why requests are slow: where the time went and why. Use when requests
  are slow, even if the traces also contain error spans.
license: Apache-2.0
---

# Latency Root Cause Analysis

## Goal

Find the span where slow requests spent their time, and the reason. A good
answer establishes:

- **Where the time went.** The span's own time, not time spent in its
  children.
- **That it explains the slowness.** It differs between slow and fast requests
  in the same window, or it dominates every request.
- **Why.** Waiting for a shared resource (a lock, queue or pool), a dependency
  that is uniformly slow, or failed and retried calls.
- **Whether anything is wrong at all.** If no span stands out, say so instead
  of naming a cause.

Slowness is a property of time, not status: error spans that cost little time
do not explain latency. Report the locus (service, operation, span ID), the
mechanism, and the span IDs you relied on.
