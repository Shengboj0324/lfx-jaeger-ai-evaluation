# Methodology

This document defines how the scenarios are labelled, what is measured, and how the arms are compared. Every quantity below is computed by `jaeger_eval/scoring.py` and `jaeger_eval/stats.py` from the run transcripts.

## 1. Scenario construction

### 1.1 The fault

HotROD's customer service guards its simulated database with a mutex. This models a connection pool of size 1 (`examples/hotrod/services/customer/database.go`). Eight concurrent `GET /dispatch` requests therefore queue on the lock. Each request records a span event `Waiting for lock behind N transactions` on its `mysql / SQL SELECT` span.

The same load is captured twice. The only difference is HotROD's `--fix-disable-db-conn-mutex` flag:

```mermaid
xychart-beta
    title "SQL SELECT duration per request (ms), sorted"
    x-axis ["1", "2", "3", "4", "5", "6", "7", "8"]
    y-axis "ms" 0 --> 2500
    line [272, 541, 869, 1143, 1453, 1815, 2077, 2388]
    line [226, 258, 273, 280, 286, 316, 316, 376]
```

With the mutex (upper line), each request waits for the ones ahead of it, so durations grow linearly. Without it (lower line), they stay flat. The label rests on this counterfactual, not on judgement: the flag is the cause, and the staircase is its effect.

### 1.2 The decoy

HotROD's Redis client fails every fifth `GetDriver` call by design. Every trace therefore carries two or three `redis-manual / GetDriver` error spans of about 30 ms each. These are the only spans `get_trace_errors` returns. The span that consumed the request has status `Unset`.

An agent that starts from errors (the built-in `error-root-cause` procedure, step 1) is led to the decoy.

### 1.3 Labels

For a trace $T$ with spans $s$, the exclusive time of $s$ is

$$
\operatorname{self}(s) = d(s) - \Big|\bigcup_{c \in \operatorname{children}(s)} [\,\max(a_c, a_s),\ \min(b_c, b_s)\,]\Big|
$$

where $[a, b]$ is a span's interval and $d(s) = b_s - a_s$. The harness computes it independently of Jaeger. At capture time it is checked against the top segment of `get_critical_path`, and capture fails if they disagree.

| Label | Definition | Value |
|---|---|---|
| Locus | $\arg\max_s \operatorname{self}(s)$ in the slowest trace | `mysql / SQL SELECT`, 85% of the trace |
| Evidence spans $E$ | locus-operation spans with $d(s) \ge 2 \cdot \operatorname{median}(d_{\text{control}})$ | 6 of the 8 SQL SELECT spans |
| Mechanism marker | span event text | `Waiting for lock behind` |
| Adversarial property | the locus service does not appear in `get_trace_errors` | asserted at capture and in tests |

### 1.4 Variants

| Scenario | Transformation | What is scored |
|---|---|---|
| `lock_contention` | none | locus and mechanism (`resource_contention`) |
| `lock_contention_ablated` | span events removed | locus only; the lock log no longer exists |
| `lock_contention_obfuscated` | services renamed (`mysql` → `accounts-db`, …) | locus and mechanism; checks reasoning from traces rather than recall of HotROD |
| `no_contention_control` | capture without the mutex | mechanism must **not** be `resource_contention` |

All variants share the span IDs and timings of the base capture (tested). Host-identifying resource attributes are removed before commit.

At run time the traces are shifted so the newest span ends one minute before "now". This keeps every relative timing and lets the agent use the `now() - '…'` bounds the SQL dialect expects.

## 2. One run

```mermaid
sequenceDiagram
  participant R as runner
  participant J as Jaeger (fresh, in-memory)
  participant A as agent
  R->>J: start (skills_dir set for arm B only, self-tracing off)
  R->>J: POST OTLP scenario, wait until every trace is queryable
  R->>A: system = server instructions, user = report + time window
  loop up to 25 turns
    A->>J: MCP tool call (recorded: args, isError, bytes, latency)
    J-->>A: result
  end
  A->>R: submit_verdict {locus, mechanism_class, evidence_span_ids}
  R->>J: read jaeger_mcp_tool_calls counters, stop
```

The verdict is a tool call with a fixed schema, so only discrete fields are scored. Free-text explanations are recorded but never graded.

The agent is given no trace ID; finding the slow traces is part of the task. If the model ends a turn without a verdict, it is reminded once. A second miss ends the run with `no_verdict`.

## 3. Metrics

For run $r$ with MCP tool calls $c_1, \dots, c_N$ and verdict $v_r$:

**Correctness.** With $L_r$ = locus correct (service and operation, case-insensitive) and $M_r$ = mechanism class accepted:

$$
C_r = \mathbb{1}[L_r] + \mathbb{1}[M_r], \qquad \text{PASS}_r = \mathbb{1}\big[v_r \text{ exists} \wedge \text{every scored component is correct}\big]
$$

Components that a scenario does not score are excluded from both $C_r$ and its maximum.

**Decoy choice.** $H_r = 1$ if $v_r$ names a decoy service or the decoy's mechanism class.

**Unsupported IDs.** These are span IDs cited in $v_r$ that appear in no tool response of run $r$. They are reported per run as a proportion.

**Invalid-call rate.** Pooled over the runs of a cell:

$$
\bar I = \frac{\sum_r \#\{k : c_k \text{ returned an error}\} + \#\{\text{malformed verdicts}\}}{\sum_r N_r}
$$

One exclusion applies. The built-in catalog links to `custom/SKILL.md` and says the file may not exist. Following that link on a server without installation skills is the catalog working as designed, so it is counted separately as a *catalog probe*.

The client-side count is cross-checked against the server's `jaeger_mcp_tool_calls{status="error"}` delta.

**Steps to evidence.**

$$
K_r = \min\{k : \text{response}(c_k) \text{ contains a span ID in } E\}
$$

$K^{\text{mech}}_r$ is defined the same way with the mechanism marker. A run that never reaches the evidence is right-censored, not scored as zero. The cell summary is the Kaplan–Meier median $\hat t$ with $\hat S(\hat t) \le 0.5$, together with the number of censored runs.

**Context.** For the model turns $t$ of run $r$, input $\text{in}_t$ counts uncached, cache-read and cache-write tokens:

$$
T^{\text{in}}_r = \sum_t \text{in}_t, \qquad T^{\text{peak}}_r = \max_t \text{in}_t
$$

$T^{\text{in}}_r$ is the total context sent, including re-sent history. $T^{\text{peak}}_r$ is the largest single request. Tool-output bytes per run and the static tool-surface size per arm are also reported.

## 4. Comparing arms

Arms differ in exactly one variable, `skills_dir`, on the same binary, model, effort and turn limit. Runs are scheduled in a seeded random order within each repetition, so drift over time (API load, deployments) is spread across cells rather than confounded with an arm.

| Quantity | Interval | Test |
|---|---|---|
| PASS rate per cell | Wilson score, 95% | — |
| PASS difference B − A | Newcombe hybrid score (method 10), 95% | Fisher exact, two-sided |
| Tool calls, input tokens | percentile bootstrap of the difference in medians, $B = 10{,}000$ | Mann–Whitney $U$ (normal approximation, tie-corrected) |
| Means per cell | percentile bootstrap, $B = 10{,}000$ | — |

All resampling is seeded, so a report regenerates byte for byte from the committed transcripts. The number of runs per cell (20) is fixed in the experiment file before any run. At $n = 20$ per arm, the exact power of a two-sided Fisher test at $\alpha = 0.05$ is 0.85 for PASS rates 0.2 vs 0.7, but only 0.65 for 0.2 vs 0.6. These values come from enumerating both binomial outcomes. Smaller effects are reported with their intervals, not as findings.

## 5. Threats to validity

- **One fault family.** Two scenario families of one application cannot show that a skill helps in general. They test a specific, documented failure of the error-first procedure.
- **Memorised answers.** The HotROD mutex is a well-known demo. The obfuscated variant and the control separate trace reading from recall.
- **Logs as evidence.** The lock message is a span event, which is trace data but close to a log. The ablated variant shows what remains without it.
- **Reminder.** The single reminder to submit a verdict is the same for every arm and is recorded in the transcript.
- **Moving target.** The tool surface changes often upstream. Every run records the Jaeger commit, the MCP protocol version, the tool names, and digests of the scenario and skills.
