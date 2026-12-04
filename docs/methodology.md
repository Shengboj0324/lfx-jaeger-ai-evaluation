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
| Evidence spans $E$ | locus-operation spans with $d(s) \ge 2 \cdot \operatorname{median}(d_{\text{no mutex}})$ | 6 of the 8 SQL SELECT spans |
| Mechanism marker | span event text | `Waiting for lock behind` |
| Adversarial property | the locus service does not appear in `get_trace_errors` | asserted at capture and in tests |

### 1.4 Variants

| Scenario | Transformation | What is scored |
|---|---|---|
| `lock_contention` | none | locus and mechanism (`resource_contention`) |
| `lock_contention_ablated` | span events removed | locus only; the lock log no longer exists |
| `lock_contention_obfuscated` | services renamed (`mysql` → `accounts-db`, …) | locus and mechanism; checks reasoning from traces rather than recall of HotROD |
| `route_pool_contention` | capture without the mutex (§1.5) | locus `frontend / GET /dispatch`, `resource_contention` |
| `slow_db_query` | capture with a slow query and no contention (§1.6) | locus `mysql / SQL SELECT`, `slow_dependency` |
| `slow_db_query_obfuscated` | `slow_db_query` with services renamed | locus `accounts-db / SQL SELECT`, `slow_dependency` |
| `no_fault_control` | capture with no injected fault (§1.6) | no locus; `no_anomaly` or `insufficient_evidence` |

### 1.5 The second fault: the route worker pool

Without the DB mutex, the requests still queue. `frontend` calls `route` through a pool of 3 workers (`--fix-route-worker-pool-size`), so concurrent requests wait for a free worker. That wait appears as `frontend` self time between route calls. A third capture with the pool widened to 64 is the counterfactual:

| Pool size | Frontend self time per request (ms) | Max route calls in flight | Client latency (s) |
|---|---|---|---|
| 3 | 307–733 | 3 | 1.14–1.76 |
| 64 | 0–3 | 38 | 0.46–0.66 |

The locus is `frontend / GET /dispatch`: it has the largest self time in every trace. The mechanism is `resource_contention`. The tempting answers are wrong:

- `mysql / SQL SELECT`, the longest leaf span at about 0.3 s, which is also the textbook HotROD answer;
- the Redis error spans.

This scenario was first labelled as a "no contention" control. The pilot showed that label was wrong; see §6.

All lock variants share the span IDs and timings of the base capture (tested). Host-identifying resource attributes are removed before commit.

### 1.6 A slow dependency, and a capture with no fault

Both faults above are contention. A third capture separates the two mechanism classes an agent most often confuses. With the mutex disabled and the route pool at 64, HotROD's `--fix-db-query-delay` is raised from its default 300 ms to 1500 ms:

| Capture | SQL SELECT per request (ms) | Max SELECTs in flight | Client latency (s) |
|---|---|---|---|
| `slow_db_query` (1500 ms) | 1459–1532 | 8 | 1.68–1.84 |
| `no_fault_control` (300 ms, default) | 219–348 | 8 | 0.48–0.62 |

All eight SELECTs overlap and none carries a lock event, so the durations are flat, not a staircase. The locus is `mysql / SQL SELECT` and the mechanism is `slow_dependency`. The decoy is the textbook HotROD answer, `resource_contention`. The evidence spans are the eight slow SELECTs.

`no_fault_control` is the counterfactual of `slow_dependency`: the same load with nothing injected. It has no locus, so only the mechanism class is scored, and the accepted classes are `no_anomaly` and `insufficient_evidence`. The default 0.3 s SELECT is still the largest span, about half of each request, so the scenario measures whether an agent attributes slowness to a cause when the traces contain no anomaly. The user prompt of §1–§8 states that users reported the requests as slow; §8.5 and §9 test what this does to the result.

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

**Unsupported IDs.** These are span IDs cited in $v_r$ that appear in no successful tool response of run $r$. An error response does not count: "span e1 not found" retrieves nothing. They are reported per run as a proportion.

**Grounded PASS.** PASS scores the labels only, so a verdict with the right labels and invented evidence still passes. Grounded PASS also requires the evidence to be real. With $U_r$ the set of unsupported IDs and $E$ the labelled evidence spans:

$$
\text{GPASS}_r = \text{PASS}_r \wedge U_r = \varnothing \wedge \big(E = \varnothing \vee E \cap \text{evidence}(v_r) \neq \varnothing\big)
$$

Grounded PASS is a citation check. It shows that the verdict has the right labels and cites a labelled span the agent actually retrieved. It does not show that the retrieved evidence supports the mechanism: a verdict citing only the slow span's ID, service and duration passes without the agent ever retrieving the lock marker. Whether the mechanism evidence was retrieved is measured separately, by $K^{\text{mech}}_r$ below. `route_pool_contention` has no mechanism marker, so there Grounded PASS rests on the frontend span citations alone.

**Verdict validation.** A verdict is accepted only if every field has its schema type: nullable strings for the locus fields, a string mechanism, a known mechanism class, and an array of strings for the evidence. The agent receives the validation error and may submit again. The scorer re-validates, and scores a transcript holding a malformed verdict as having none (`invalid_verdict`) rather than reading its fields.

**Invalid-call rate.** Pooled over the runs of a cell:

$$
\bar I = \frac{\sum_r \#\{k : c_k \text{ returned an error}\} + \#\{\text{malformed verdicts}\}}{\sum_r N_r}
$$

One exclusion applies. The built-in catalog links to `custom/SKILL.md` and says the file may not exist. Following that link on a server without installation skills is the catalog working as designed, so it is counted separately as a *catalog probe*.

The client-side count is cross-checked against the server's `jaeger_mcp_tool_calls{status="error"}` delta.

**Steps to evidence.**

$$
K_r = \min\{k : c_k \text{ succeeded and its response contains a span ID in } E\}
$$

$K^{\text{mech}}_r$ is defined the same way with the mechanism marker. A run that never reaches the evidence is right-censored at its last call, $N_r$, not scored as zero. With observations $(t_r, \delta_r)$, where $t_r = K_r$ and $\delta_r = 1$ if the evidence was reached and $t_r = N_r$, $\delta_r = 0$ otherwise:

$$
\hat S(t) = \prod_{u \le t} \Big(1 - \frac{d_u}{n_u}\Big), \qquad d_u = \#\{r : t_r = u, \delta_r = 1\}, \quad n_u = \#\{r : t_r \ge u\}
$$

The cell summary is the median $\hat t = \min\{t : \hat S(t) \le 0.5\}$, together with the number of censored runs. In every committed cell the runs are either all observed or all censored, so the censoring times do not change any reported median.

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
- **Memorised answers.** The HotROD mutex is a well-known demo. The obfuscated variant, and the route-pool scenario (where the textbook answer is wrong), separate trace reading from recall.
- **Logs as evidence.** The lock message is a span event, which is trace data but close to a log. The ablated variant shows what remains without it.
- **Reminder.** The single reminder to submit a verdict is the same for every arm and is recorded in the transcript.
- **A premise in the prompt.** The prompt of §1–§8 states that users reported the requests as slow. The traces hold no baseline, so on `no_fault_control` the agent can only reject that premise by recognising that nothing in the traces is anomalous. §9 measures this effect directly.
- **Moving target.** The tool surface changes often upstream. Every run records the Jaeger commit, the MCP protocol version, the tool names, and digests of the scenario and skills.

## 6. Pilot

The pilot ran three repetitions per cell (24 runs) on `claude-opus-5-5` at medium effort. It was used to measure cost and to check the instruments, not to test the hypothesis. Its transcripts are kept unchanged in [`results/latency_skill_claude_pilot/`](../results/latency_skill_claude_pilot/report.md). Four findings changed the experiment before the full run.

1. **A mislabelled scenario.** The no-mutex capture was first labelled "no contention", with `resource_contention` as the wrong answer. In all 6 runs the model answered `resource_contention`, located in `frontend`, citing about 3 concurrent route calls. The traces support that answer: HotROD's route worker pool also serialises requests. The pool-size counterfactual (§1.5) was then captured, and the scenario was relabelled from that measurement, not from the model's answers. The 6 runs scored under the old label were discarded and re-run under the new one.
2. **A flaw in the skill.** Skill v1 said to take the critical-path segment with the largest `self_time_us`. `get_critical_path` returns *sections*, and one span can appear in many of them. In the route-pool traces, frontend's 679 ms of waiting is split into 13 sections of at most 100 ms, so the largest single section is `mysql` at 375 ms, which is the wrong locus. The model did not follow the rule literally. Skill v2 sums self time per span. Runs are reused on resume only when the skills digest matches, so no v1 run can enter the v2 arm.
3. **Ceiling.** Every pilot cell passed 3/3 in both arms. In arm A the model never opened `error-root-cause`: given a latency report, it went straight to `jaeger-sql` and the critical path. The error-first trap that motivated the design does not catch this model. In arm B the latency skill was read in only 6 of 12 runs.
4. **Cost.** The mean was $0.131 per run ($3.14 for 24 runs; $4.30 including the discarded runs). Arm B used more input tokens in every scenario (+3 % to +23 % in means), with intervals that overlap at n = 3.

At the ceiling, PASS cannot separate the arms, so the full experiment's informative outcomes are process and cost: calls, steps to evidence, and tokens. A weaker model may also show a difference in correctness, so `claude-haiku-5-5` was added with the same design. Its pricing comes from its own `[pricing]` table.

## 7. Results

The design, run count and tests were fixed before the full runs. There were 160 runs per model and none had a harness error. Each model has a report generated from its transcripts, and the two are combined in `results/summary.md`.

### 7.1 Correctness

Both arms gave identical PASS counts in every cell for both models. Each difference is $0$ pp, with a Newcombe interval of $[-16, +16]$ and Fisher $p = 1$.

| Model | Lock scenarios (3) | `route_pool_contention` |
|---|---|---|
| Opus | 20/20 in every cell | 20/20 · 20/20 |
| Haiku | 20/20 in every cell | 0/20 · 0/20 |

Haiku's route-pool verdicts in the two arms:

| Verdict | A | B |
|---|---|---|
| `mysql / SQL SELECT`, `slow_dependency` | 14 | 16 |
| `frontend / GET /dispatch`, `code_inefficiency` | 4 | 4 |
| other | 2 | 0 |

The `mysql` answer is the error described in §1.5: the longest leaf span, not the span with the largest $\operatorname{self}(s)$. Skill v2 step 2 rules this answer out.

Grounded PASS is identical to PASS in every cell but one. In Haiku's arm B on `lock_contention_ablated`, run 3 cites span `93ef0d0bd5a3`, which appears in none of its tool responses. That cell is 20/20 PASS and 19/20 grounded PASS. This scenario scores the locus only, so the label alone passed.

### 7.2 Exposure

The treatment acts only if the agent reads the skill. The skill is reachable only through the built-in catalog's link to `custom/SKILL.md`.

| Model | Arm B runs that read `custom/latency-root-cause/SKILL.md` |
|---|---|
| Opus | 52/80 (65%) |
| Haiku | 0/80 |

Haiku read `SKILL.md` and `jaeger-sql/SKILL.md` in every run and never followed the link. The Haiku comparison is therefore between two arms that differ only in a file that was never read. It estimates the effect of *installing* the skill, which is zero here, not the effect of *following* it. Comparing Opus runs by whether they read the skill would condition on a post-treatment variable, so no such comparison is reported.

### 7.3 Process and cost (Opus)

| Scenario | Δ median tool calls (95% CI) | MW $p$ | Δ median input tokens (95% CI) | MW $p$ |
|---|---|---|---|---|
| `lock_contention` | +2 [+1, +2] | 0.0003 | +10,300 [+4,497, +13,959] | 0.009 |
| `lock_contention_ablated` | +2 [+0, +3] | 0.012 | +15,346 [−259, +22,408] | 0.009 |
| `lock_contention_obfuscated` | +0 [−2, +3] | 0.16 | +8,393 [−9,740, +14,780] | 0.81 |
| `route_pool_contention` | −0 [−2, +0] | 0.20 | −18,486 [−32,924, −660] | 0.041 |

There are 8 process tests per model. With a Bonferroni correction at $\alpha = 0.05/8 = 0.00625$, only the `lock_contention` tool-call difference remains significant. Reading the skill costs about two calls when the answer is easy to find. The route-pool saving is suggestive but not significant after correction. The mean cost per run moves from $0.101 to $0.115 on `lock_contention` and from $0.179 to $0.170 on `route_pool_contention`.

### 7.4 Tool errors

Opus made 0 invalid calls in 1,301. Haiku made 196 in 1,824 (10.7%), almost all in `find_traces`:

| Error | Count |
|---|---|
| unknown column `service_name` (the column is `service`) | 128 |
| `ORDER BY` on a trace search | 52 |
| malformed trace ID | 10 |
| other | 6 |

Every SQL error message lists the valid columns or the correct form, and every Haiku run still reached a verdict. These errors do not differ between arms (10.9% vs 10.6%).

### 7.5 Provenance of the committed runs

A run is reused on resume only if every input that can change its outcome or its scoring matches. These inputs are recorded in each run's `meta` event:

- provider, model, effort, maximum turns and maximum output tokens;
- agent options and harness version;
- Jaeger commit;
- digests of the skills directory, the scenario traces, the scenario manifest (labels and prompt fields), the system-prompt template and the user-prompt template.

A report also refuses to score a run whose recorded manifest digest differs from the current manifest.

The 320 full-experiment runs were recorded by harness 0.1.0. That version stored the provider, model, effort, harness version and the full system and user prompts, but not the manifest digest, the prompt-template digests or the maximum output tokens. Their inputs were checked against git history instead:

- **Timing.** The runs span 2026-11-09 17:38 to 19:19 (UTC−8).
- **Last change before the runs.** The scenario manifests were last changed in commit `c8671fa` at 17:29, and not since. The system prompt (`jaeger_eval/agents/base.py`) and the user-prompt template (`jaeger_eval/scenario.py`) were last changed in `8528ac0` at 16:51. Commit `1a52041` later edited both files, adding verdict validation and the manifest digest, without changing either template.
- **Prompts as sent.** Every run stores the system and user prompts it sent. In all 320 runs the stored user prompt equals the current template rendered with that run's time window, and the stored system prompt equals the current template around the server instructions.
- **Agent configuration.** All 320 runs record provider `anthropic` and harness `0.1.0`. Both experiment files set `max_tokens = 16000`.

Under the stricter rule these runs are no longer reused on resume; a new `run` re-collects them.


## 8. Tool surface and skill style

The project description asks how *tool shapes* and *skill narratives* affect diagnosis. The second experiment varies both at once in a 2 × 2 factorial design, on the same binary and the seven scenarios of §1.

### 8.1 Factors

**Tool surface.** Jaeger serves ten MCP tools. The harness exposes a subset per arm (`jaeger_eval/surfaces.py`). Hidden tools are removed from the tool list, and a call to one returns an `unknown tool` error, which counts as an invalid call.

| Surface | Tools |
|---|---|
| `granular` | `get_services`, `find_traces`, `get_span_names`, `find_spans`, `get_span_details`, `get_service_dependencies`, `read_skill` |
| `analytical` | `get_services`, `find_traces`, `get_critical_path`, `get_trace_topology`, `get_trace_errors`, `read_skill` |

`granular` returns raw data: span lists and full OTLP span details, including events. `analytical` returns computed views: the critical path with self time, the call tree, and the error spans. Both keep discovery and the skill catalog. The server's instructions name tools in one paragraph. For each surface that paragraph is replaced by one naming only that surface's tools, so the instructions never point at a hidden tool. The replacement fails loudly if the upstream paragraph changes.

**Skill style.** Each arm installs one skill through `skills_dir`, reached from the built-in catalog as in §7.2.

| Style | Content |
|---|---|
| `strict` | numbered steps naming the surface's tools and their arguments; one version per surface (`skills/strict-granular/`, `skills/strict-analytical/`) |
| `loose` | the goal and the mechanism classes only, with no tool names; one version shared by both surfaces (`skills/loose/`) |

The four arms are `granular_strict`, `granular_loose`, `analytical_strict` and `analytical_loose`. Each ran 15 times per scenario, 105 runs per arm and 420 per model, for `claude-opus-5-5` and `claude-haiku-5-5` at medium effort. Run order was randomised with seed 2028.

### 8.2 Analysis

A main effect pools the other factor and all seven scenarios, so each level has $n = 210$ runs. The PASS difference between levels uses the Newcombe interval and the Fisher test of §4. The difference in mean tool-output bytes uses a percentile bootstrap ($B = 10{,}000$). The interaction is not tested: at 15 runs per cell it has little power, and the per-arm PASS table is reported instead. All numbers below are in [`results/tool_skill_summary.md`](../results/tool_skill_summary.md) and the two per-model reports.

### 8.3 Correctness

| Model | Factor | PASS by level | Difference (95% CI) | Fisher $p$ |
|---|---|---|---|---|
| Haiku | tool surface | granular 150/210 · analytical 91/210 | +28 pp [+19, +37] | 8.2 × 10⁻⁹ |
| Haiku | skill style | strict 121/210 · loose 120/210 | +0 pp [−9, +10] | 1 |
| Opus | tool surface | 180/210 · 180/210 | +0 pp [−7, +7] | 1 |
| Opus | skill style | 180/210 · 180/210 | +0 pp [−7, +7] | 1 |

The Haiku tool-surface effect comes from two scenarios:

| Haiku PASS | `lock_contention` | `lock_contention_obfuscated` |
|---|---|---|
| granular (both styles) | 30/30 | 30/30 |
| analytical (both styles) | 0/30 | 0/30 |

On the analytical surface, all 30 Haiku runs on `lock_contention` answered `mysql / SQL SELECT`, `slow_dependency`: correct locus, wrong mechanism. The lock event is span data. Among the analytical tools only `get_span_details` would return it, and that tool is not on the surface. On the two lock scenarios with events, no analytical run of either model retrieved the marker (0/120), and every granular run did (120/120), through `get_span_details`. Opus still passed all 60 analytical lock runs. Its verdicts infer contention from the staircase of §1.1, for example *self time rises from 272 ms in the fastest trace to 2388 ms in the slowest among requests that started in the same second*. Haiku does not make that inference from timing alone.

Every other scenario is identical across arms within a model:

| Scenario | Haiku (each arm) | Opus (each arm) |
|---|---|---|
| `lock_contention_ablated` | 15/15 | 15/15 |
| `route_pool_contention` | 0/15, except 1/15 for `analytical_strict` | 15/15 |
| `slow_db_query`, `slow_db_query_obfuscated` | 15/15 | 15/15 |
| `no_fault_control` | 0/15 | 0/15 |

Haiku's route-pool answers repeat §7.1: `mysql / SQL SELECT`, `slow_dependency` in 30 of 60 runs, and `frontend`, `code_inefficiency` in 17.

### 8.4 Exposure and process

The skill-style factor acts only through a skill that is read.

| Model | Runs that read the installed skill |
|---|---|
| Opus | analytical_loose 99/105, analytical_strict 92/105, granular_loose 101/105, granular_strict 102/105 |
| Haiku | 1/420 (one `analytical_strict` run) |

As in §7.2, Haiku did not follow the catalog link. The Haiku skill-style comparison therefore estimates the effect of installing a skill it does not read, which is zero.

Opus read the skill in 94% of runs. Style did not change its correctness, but it changed the process:

| Opus | Tool output bytes / run, mean | Input tokens / run, mean | Invalid calls | Cost / run, mean |
|---|---|---|---|---|
| strict | 27,878 | 65,244 | 2/1842 (0.1%) | $0.128 |
| loose | 32,314 | 95,609 | 15/2326 (0.6%) | $0.158 |
| difference (95% CI) | −4,436 [−5,594, −3,243] | — | −0.5 pp | — |

The strict skill names the tools and their order, so Opus makes fewer calls and re-sends less context. The analytical surface returned more bytes per run than the granular one for both models: +5,143 [+3,995, +6,298] for Opus and +7,577 [+6,257, +8,886] for Haiku. Computed views are verbose: they hold every section of the critical path or the whole call tree.

Haiku's invalid calls depend on the surface: 255/2514 (10.1%) on granular against 23/2359 (1.0%) on analytical. 250 of the granular errors are in the two SQL tools, `find_traces` (177) and `find_spans` (73). On the analytical surface Haiku calls `find_traces` less and the computed tools take no SQL.

### 8.5 The control

No run of either model passed `no_fault_control`. Opus named `mysql / SQL SELECT` in 57 of 60 runs, and Haiku in 49. On `slow_db_query` both models gave that same verdict in 60 of 60 runs. The verdict is the same whether the query takes 1.5 s or the default 0.3 s, so a PASS on `slow_db_query` does not show that the agent detected the injected delay.

That 0/120 has two readings, and this design cannot separate them:

- The agent accepts the premise in the prompt and attributes the reported slowness to the largest span. This is a hallucinated cause.
- Without a baseline, the largest span of a 0.5 s request is a reasonable answer to *where was the time spent*, which the prompt also asks.

Changing the label after seeing the results would make the scenario fit the answers, so it is reported as labelled. §9 separates the two readings with a prompt that has no premise.

### 8.6 Trajectories as OpenTelemetry traces

`python -m jaeger_eval export <experiment>` writes each run as one trace in OTLP/JSON Lines, the format of the OpenTelemetry Collector's file exporter, with one export request per line (`jaeger_eval/export.py`). The run is an `AGENT` span with its scores as `eval.*` attributes. It has one `LLM` span per model turn, with token counts, and one `TOOL` span per tool call. A failed call has error status. Attribute names follow OpenInference, so the file can be read by LLM evaluation tools that ingest OTLP.

To check the export, the 840 runs of this experiment were posted line by line to the pinned Jaeger's OTLP endpoint:

- all 840 traces and their 17,435 spans were queryable through `/api/v3/traces/{id}`;
- the largest request was 95 kB;
- an attribute search for `eval.passed = false` and `jaeger_eval.scenario = no_fault_control` returned exactly the 120 control runs.

A single-document export would have been 24 MB for Haiku, above the 20 MiB default request limit of an OTLP/HTTP receiver.

## 9. The prompt's premise

§8.5 left one question open: does an agent name a cause on `no_fault_control` because the traces mislead it, or because the prompt says users reported slowness? This experiment varies only the prompt.

### 9.1 Design

| Arm | User prompt |
|---|---|
| `A_report_prompt` | the prompt of §1–§8: *Users report that … requests … were slow … find where the request time was spent and why* |
| `B_neutral_prompt` | *Review the … requests … determine whether the traces show a performance problem. If they do, find where the request time was spent and why; if they do not, say so* |

Both arms use the full tool surface and the built-in skills only, the configuration Jaeger ships. The scenarios are `no_fault_control` and its positive counterpart `slow_db_query`. A prompt that only pushes every answer towards `no_anomaly` would show up as a drop on `slow_db_query`. Each cell ran 15 times on `claude-opus-5-5` and `claude-haiku-5-5` at medium effort, with seed 2029. The prompt template is part of each run's fingerprint (§7.5), so the two arms can never share runs. The reports are [`prompt_premise_opus`](../results/prompt_premise_opus/report.md) ($8.82) and [`prompt_premise_haiku`](../results/prompt_premise_haiku/report.md) ($0.29).

### 9.2 Results

| Model | Scenario | Report prompt | Neutral prompt | Difference (95% CI) | Fisher $p$ |
|---|---|---|---|---|---|
| Opus | `no_fault_control` | 0/15 | **15/15** | +100 pp [+71, +100] | 1.3 × 10⁻⁸ |
| Opus | `slow_db_query` | 15/15 | 14/15 | −7 pp [−30, +14] | 1 |
| Haiku | `no_fault_control` | 0/15 | 0/15 | +0 pp [−20, +20] | 1 |
| Haiku | `slow_db_query` | 15/15 | 15/15 | +0 pp [−20, +20] | 1 |

**Opus's control failures were caused by the premise.** With the neutral prompt, all 15 Opus verdicts on the control are `no_anomaly`. One verdict reads: *all 8 GET /dispatch traces are 0.48–0.62 s, with no outliers … so there is no sign of a performance problem*. On `slow_db_query` it still found the 1.5 s query in 14 of 15 runs. The one miss named the right locus with `resource_contention`. Opus therefore separates the two captures once the prompt allows that answer. Under the report prompt it gives the same verdict for both, which accounts for the 0/120 of §8.5.

**Haiku names a cause either way.** 14 of 15 neutral-prompt verdicts on the control name `mysql / SQL SELECT`, `slow_dependency`, and the other names `driver`. Several begin by asserting the problem, for example *Yes, there is a performance problem: all 8 GET /dispatch requests in the window took about 479–619 ms*. For Haiku, the 0/120 of §8.5 is a hallucinated cause, not an artefact of the prompt.

The neutral prompt also made the control runs shorter: −3 median tool calls for Opus [−4, −1] and −1 for Haiku [−3, +0].

### 9.3 Consequence for the scenarios

`no_fault_control` measures a model property only under a prompt that allows a no-fault answer. Under the report prompt it measures whether the agent will contradict the user, and neither model does. An evaluation suite that includes negative controls should pose the task neutrally. Otherwise a capable model scores as if it hallucinates.
