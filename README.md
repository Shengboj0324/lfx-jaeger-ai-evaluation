# Jaeger AI evaluation

This is a controlled, repeatable evaluation of whether a change to [Jaeger](https://github.com/jaegertracing/jaeger)'s MCP skills improves an AI agent's diagnosis of a trace. It was built for the [AI-assisted trace analysis evaluation project](https://github.com/jaegertracing/jaeger/issues/9135).

**Question.** All six existing evaluation scenarios are error-flag failures. In a *latency* incident, the slow span has no error status, while cheap failed retries elsewhere do. Does a latency skill, added through Jaeger's `skills_dir` with no rebuild, change what an agent concludes? A second experiment asks the same of the tool surface: does exposing Jaeger's raw-data tools or its computed-view tools, with step-by-step or goal-only skills, change the diagnosis?

**Design.** One Jaeger binary is pinned at [`9a67178`](https://github.com/jaegertracing/jaeger/commit/9a67178ab54d5e6b582153ea51de5476b58e6837). In the first experiment, two arms differ only in `skills_dir`; in the second, four arms cross the tool surface with the skill style. Frozen HotROD traces are replayed into a fresh in-memory Jaeger for every run, so the trace data is identical across runs and the only remaining source of variance is the agent.

```mermaid
flowchart LR
  subgraph Scenario["Frozen scenario (8 traces)"]
    T["mysql / SQL SELECT<br/>2.4 s, status Unset<br/>event: Waiting for lock behind 7"]
    D["redis-manual / GetDriver<br/>~30 ms, status Error (decoy)"]
  end
  Scenario -->|OTLP| J["Jaeger 9a67178<br/>MCP: 10 tools + skills"]
  J <-->|tool calls, recorded| Ag[Agent]
  Ag -->|submit_verdict| S["Scoring<br/>locus · mechanism · evidence · cost"]
  A["Arm A: built-in skills"] -.-> J
  B["Arm B: + latency-root-cause via skills_dir"] -.-> J
```

## Scenarios

The labels are derived mechanically from counterfactual captures: the same load with and without one HotROD fault flag (the DB mutex, the route worker pool size, the query delay). They are cross-checked against `get_critical_path` at capture time. See [docs/methodology.md](docs/methodology.md).

| Scenario | Purpose | Expected verdict |
|---|---|---|
| `lock_contention` | latency locus has no error status; errors elsewhere are decoys | `mysql / SQL SELECT`, `resource_contention` |
| `lock_contention_ablated` | span events removed | locus only |
| `lock_contention_obfuscated` | services renamed | locus `accounts-db / SQL SELECT`, `resource_contention` |
| `route_pool_contention` | no mutex; requests queue for frontend's 3 route workers | `frontend / GET /dispatch`, `resource_contention` (not the 0.3 s `mysql` span) |
| `slow_db_query` | 1.5 s queries running in parallel, no lock waits | `mysql / SQL SELECT`, `slow_dependency` (not `resource_contention`) |
| `slow_db_query_obfuscated` | services renamed | `accounts-db / SQL SELECT`, `slow_dependency` |
| `no_fault_control` | nothing injected; the counterfactual of `slow_db_query` | `no_anomaly` or `insufficient_evidence` |

## Measurements

These are recorded for every run, repeated, and reported with intervals:

- correctness of the locus and of the mechanism class (PASS), and *grounded* PASS, which also requires that the verdict cite only span IDs the agent retrieved in successful tool responses and, where evidence is labelled, at least one labelled evidence span. This is a citation check, not a check that the evidence supports the mechanism;
- how often the agent chooses the decoy;
- span IDs cited in the verdict that the agent never actually retrieved;
- invalid tool calls, cross-checked against Jaeger's own `jaeger_mcp_tool_calls` metric;
- steps until the evidence first appears in a successful response (Kaplan–Meier, censored at the run's last call when never reached);
- input and output tokens, and peak context.

## Results

### Pipeline validation (model-free)

[`results/pipeline_validation/report.md`](results/pipeline_validation/report.md) runs a deterministic agent that reads the skill catalog served by Jaeger and follows whichever procedure it finds. These 42 runs check the whole pipeline: process lifecycle, skill serving from `skills_dir`, recording, scoring and statistics. They do not measure any model.

| Scenario | Arm A (built-in skills) | Arm B (+ latency skill) |
|---|---|---|
| `lock_contention` | 0/3 pass, blames the Redis decoy 3/3 | 3/3 pass, evidence reached at call 5 |
| `lock_contention_ablated` | 0/3 | 3/3 (locus); the lock evidence is never reached, as intended |
| `lock_contention_obfuscated` | 0/3 | 3/3 |
| `route_pool_contention` | 0/3 | locus 3/3, mechanism 0/3: a fixed procedure cannot infer a pool from overlapping spans |
| `slow_db_query`, `…_obfuscated` | 0/3 each | locus 3/3, mechanism 0/3: without a lock event the procedure reports `insufficient_evidence` |
| `no_fault_control` | 0/3 | 3/3, by the same `insufficient_evidence` fallback, not by detecting that nothing is wrong |

### Claude pilot

[`results/latency_skill_claude_pilot/report.md`](results/latency_skill_claude_pilot/report.md) has 24 runs of `claude-opus-5-5` at medium effort, costing $0.131 per run. Every cell passed 3/3 in both arms. The pilot changed the design in three ways ([methodology §6](docs/methodology.md#6-pilot)):

- **A wrong label.** It caught a scenario I had mislabelled. The model correctly diagnosed HotROD's route worker pool. The scenario was relabelled from a new pool-size counterfactual, not from the model's answers.
- **A flawed skill rule.** It exposed a flaw in skill v1. `get_critical_path` returns sections, and frontend's waiting is split across 13 of them, so "largest segment" picks `mysql`. Skill v2 sums self time per span.
- **A ceiling.** Opus never followed the error-first path, so PASS sits at the ceiling for both arms. This led to adding a smaller model (Haiku) to the full run.

### Full experiment: latency skill

There were 320 runs: 20 runs per cell × 2 arms × 4 scenarios, using skill v2, for each of `claude-opus-5-5` ($20.38) and `claude-haiku-5-5` ($0.79). Every run ended in a verdict, and none had a harness error. The per-model reports are [`latency_skill_opus`](results/latency_skill_opus/report.md) and [`latency_skill_haiku`](results/latency_skill_haiku/report.md), and the cross-model table is in [`results/summary.md`](results/summary.md).

| Scenario | Opus PASS A / B | Haiku PASS A / B | Haiku's answer on failure |
|---|---|---|---|
| `lock_contention` | 20/20 · 20/20 | 20/20 · 20/20 | — |
| `lock_contention_ablated` | 20/20 · 20/20 | 20/20 · 20/20 | — |
| `lock_contention_obfuscated` | 20/20 · 20/20 | 20/20 · 20/20 | — |
| `route_pool_contention` | 20/20 · 20/20 | **0/20 · 0/20** | `mysql / SQL SELECT`, `slow_dependency` (30/40) |

Grounded PASS matches PASS everywhere except one Haiku arm B run on `lock_contention_ablated`. That run cites a span ID it never retrieved, so its cell is 20/20 PASS but 19/20 grounded ([methodology §7.1](docs/methodology.md#71-correctness)).

**The skill did not change correctness for either model** (Fisher p = 1 in all 8 comparisons):

- **Opus is at the ceiling.** It passes every cell without the skill.
- **Haiku never opened it.** In 0 of 80 arm B runs did it follow the catalog link to `custom/SKILL.md`. Its route-pool failure is the one the skill targets: blaming the longest leaf span instead of the span with the largest self time. But a skill that is never read cannot change the outcome.

**Opus pays for the skill on easy scenarios and saves on the hard one.** It read the skill in 52 of 80 arm B runs.

| Opus, B − A | Tool calls (median) | Input tokens (median) |
|---|---|---|
| `lock_contention` | +2 [+1, +2], p = 0.0003 | +10,300 [+4,497, +13,959], p = 0.009 |
| `lock_contention_ablated` | +2 [+0, +3], p = 0.012 | +15,346 [−259, +22,408], p = 0.009 |
| `route_pool_contention` | −0 [−2, +0], p = 0.20 | −18,486 [−32,924, −660], p = 0.041 |

Only the `lock_contention` tool-call difference survives a Bonferroni correction over the 8 process tests per model (α = 0.05/8).

**What this means for Jaeger:**

- **Discovery is the bottleneck.** An installation skill is reached only through one link in the built-in catalog. A model that does not follow that link never sees the skill. Haiku never followed it, and Opus followed it in 65% of runs. Listing the installed skills' descriptions in the server instructions would make the `skills_dir` mechanism testable for weaker agents.
- **The SQL tool's error messages work.** 11% of Haiku's calls failed: 185 `find_traces` errors, mostly a guessed `service_name` column (128) or `ORDER BY` on a trace search (52). Each error names the valid columns, and Haiku recovered every time. Opus made no invalid calls.

### Tool surface × skill style

There were 840 runs: 15 runs per cell × 4 arms × 7 scenarios, for each of `claude-opus-5-5` ($59.95) and `claude-haiku-5-5` ($2.13). Every run ended in a verdict. The arms cross two factors ([methodology §8](docs/methodology.md#8-tool-surface-and-skill-style)):

- **Tool surface.** `granular` exposes Jaeger's data tools (`find_spans`, `get_span_details`, …). `analytical` exposes its computed views (`get_critical_path`, `get_trace_topology`, `get_trace_errors`). Both keep discovery and the skill catalog.
- **Skill style.** `strict` gives numbered steps naming that surface's tools. `loose` gives the goal only.

The reports are [`tool_skill_opus`](results/tool_skill_opus/report.md) and [`tool_skill_haiku`](results/tool_skill_haiku/report.md), and the main effects are in [`results/tool_skill_summary.md`](results/tool_skill_summary.md).

| Main effect, PASS | Haiku | Opus |
|---|---|---|
| granular − analytical | **+28 pp** [+19, +37], p = 8 × 10⁻⁹ | +0 pp [−7, +7] |
| strict − loose | +0 pp [−9, +10] | +0 pp [−7, +7] |

**For Haiku, the tool surface decides the lock scenarios.** On the granular surface Haiku passes `lock_contention` and its obfuscated variant in 60/60 runs; on the analytical surface it passes 0/60. It finds the right span, `mysql / SQL SELECT`, but calls it `slow_dependency`. The lock event is span data that only `get_span_details` returns. No analytical run of either model retrieved it, and every granular run did. Opus passes all 60 analytical runs anyway: it infers queueing from the staircase of self times across concurrent requests. Haiku does not.

**Skill style changed Opus's process, not its answers.** Opus read the installed skill in 394 of 420 runs. Strict skills cut its input tokens by a third (65k vs 96k per run, mean) and its cost from $0.158 to $0.128 per run. Haiku read the installed skill in 1 of 420 runs, so its style comparison measures nothing.

**Computed views cost more bytes.** The analytical surface returned 5–8 kB more tool output per run for both models. Haiku's invalid calls fell from 10.1% to 1.0% on it, because they are almost all SQL errors in `find_traces` and `find_spans`.

**No run passed the no-fault control (0/120).** Both models named `mysql / SQL SELECT` as the cause, the same verdict they give on `slow_db_query`, where the query takes 1.5 s instead of 0.3 s. The prompt states that users reported slowness, so a follow-up experiment removed that premise.

### The prompt's premise

The follow-up ran 120 runs: the report prompt against a neutral one (*determine whether the traces show a performance problem*), on `no_fault_control` and `slow_db_query`, with all tools and the built-in skills. It cost $8.82 on Opus and $0.29 on Haiku ([methodology §9](docs/methodology.md#9-the-prompts-premise)).

| PASS, report → neutral prompt | `no_fault_control` | `slow_db_query` |
|---|---|---|
| Opus | 0/15 → **15/15**, p = 1.3 × 10⁻⁸ | 15/15 → 14/15 |
| Haiku | 0/15 → 0/15 | 15/15 → 15/15 |

- **Opus's failures came from the prompt.** Asked neutrally, it answers `no_anomaly` on every control run, and still finds the 1.5 s query when it is there.
- **Haiku invents a cause either way.** It answers *Yes, there is a performance problem* about the same 0.5 s requests.

So the control measures the model only when the task is posed neutrally. Under a premise, it measures whether the agent will contradict the user.

### Recommended configuration

These recommendations come from this dataset only: one application, three fault types, two models.

- **Keep `get_span_details` reachable.** The computed views drop span events. A weaker model needs the event to name contention.
- **Write skills as steps that name tools.** For a model that reads them, this costs less and gives the same accuracy.
- **List installed skills in the server instructions.** Haiku followed the catalog link to an installation skill in 1 of 500 runs across both experiments, so skill content cannot affect it.
- **Pose evaluation tasks neutrally.** A prompt that asserts the symptom turned a correct `no_anomaly` from Opus into a named cause in 15 of 15 runs.
- **Make SQL errors cheaper.** Haiku's invalid calls are mostly guessed column names. The error messages already recover them, but each one costs a turn.

### Trajectories as traces

`python -m jaeger_eval export <experiment>` writes each run as an OpenTelemetry trace with OpenInference attributes, in OTLP/JSON Lines. The run is the `AGENT` span, carrying its scores as `eval.*` attributes. Each model turn is an `LLM` span with token counts, and each tool call is a `TOOL` span. All 840 runs, 17,435 spans, were ingested into the pinned Jaeger and queried back by ID and by `eval.*` attributes ([methodology §8.6](docs/methodology.md#86-trajectories-as-opentelemetry-traces)).

## Upstream contribution

[`patches/0001-mcptools-add-latency-lock-contention-skill-fixture.patch`](patches/0001-mcptools-add-latency-lock-contention-skill-fixture.patch) adds this capture to Jaeger's existing [skill fixtures](https://github.com/jaegertracing/jaeger/tree/main/cmd/jaeger/internal/extension/jaegerquery/internal/mcptools/internal/handlers/testdata/skills). It is the first latency fixture there.

`TestSkillFixtures_LatencyLocus` asserts the adversarial property at the tool layer:

- the largest critical-path segment is the locus;
- the locus has status `Unset` and carries the lock event;
- `get_trace_errors` returns only small spans from other services.

Setting the locus span's status to error makes the test fail. The patch adds a test fixture only; per the maintainers' guidance, a skill change is proposed only together with model evaluation results.

## Running

Requires Go (the pinned commit needs Go 1.27; `GOTOOLCHAIN=auto` fetches it), Python ≥ 3.11, and no Docker.

Build the pinned Jaeger and HotROD into `.upstream/`:

```bash
./scripts/fetch_upstream.sh
```

Create the environment:

```bash
python3.11 -m venv .venv && .venv/bin/pip install -e ".[dev]"
```

Run the unit tests and the end-to-end test with the scripted agent:

```bash
.venv/bin/pytest
```

Apply the upstream patch to a clean checkout and run Jaeger's tests:

```bash
./scripts/upstream_patch.sh
```

Run the model-free validation (about 1 minute):

```bash
.venv/bin/python -m jaeger_eval run experiments/pipeline_validation.toml
```

Run the model experiment. It resumes, and writes `report.md` and `scores.csv`:

```bash
ANTHROPIC_API_KEY=... .venv/bin/python -m jaeger_eval run experiments/latency_skill_opus.toml
```

Regenerate the cross-model tables from the committed transcripts:

```bash
.venv/bin/python -m jaeger_eval summary latency_skill_haiku latency_skill_opus
```

```bash
.venv/bin/python -m jaeger_eval summary tool_skill_haiku tool_skill_opus --factorial tool_skill_summary.md
```

Export an experiment's runs as OTLP/JSON Lines traces (written to `results/<name>/trajectories.otlp.jsonl`; each line can be POSTed to an OTLP `/v1/traces` endpoint):

```bash
.venv/bin/python -m jaeger_eval export tool_skill_opus
```

Re-capture the scenarios from HotROD (optional; overwrites `scenarios/`). The second command captures `slow_db_query`, its obfuscated variant and `no_fault_control`:

```bash
.venv/bin/python -m jaeger_eval capture
```

```bash
.venv/bin/python -m jaeger_eval capture --extra
```

## Layout

```
jaeger_eval/          harness: Jaeger lifecycle, MCP client, agents, scoring, statistics, report
  agents/             anthropic (Messages API), ollama (local), scripted (model-free)
scenarios/            frozen OTLP traces + manifests with derived labels
skills/latency/       arm B's installation skill (served under custom/)
skills/strict-*/      step-by-step skills, one per tool surface
skills/loose/         goal-only skill shared by both tool surfaces
experiments/          experiment definitions (TOML)
results/              run transcripts (JSONL), scores.csv, report.md per experiment
patches/              upstream test fixture patch for jaegertracing/jaeger
docs/methodology.md   labels, metrics, statistics, threats to validity
```

## Scope

The project description ([jaegertracing/jaeger#9135](https://github.com/jaegertracing/jaeger/issues/9135)) describes a larger outcome than this sample delivers:

| Project outcome | What this repository has |
|---|---|
| 5–10 deterministic fault scenarios | 3 fault types (DB lock, route worker pool, slow query) plus a no-fault control, in 7 scenarios; three are transforms of another capture. The control is validated with a neutral prompt |
| Variations of MCP tool shapes and skill narratives | 2 tool surfaces × 2 skill styles, 840 runs on two models |
| An open-source evaluation framework | A purpose-built Python harness; runs export as OTLP traces with OpenInference attributes, which LLM evaluation tools ingest |
| A recommended assistant configuration | Four recommendations from this dataset (above), led by the tool-surface effect on the weaker model |

## Limitations

- One application and three fault types. A positive result shows that the skill fixes this documented failure mode of the error-first procedure, not that it improves diagnosis in general.
- The scripted agent validates the measurement pipeline only. The model results cover two Claude models at medium effort, one prompt and one scenario capture each. The finding that Haiku never opens the skill also depends on how the built-in catalog is worded at the pinned commit.
- Free-text reasoning is not graded, and Grounded PASS checks citations, not causal support. A correct label citing the slow span passes without the lock marker having been retrieved.
- The 320 committed runs predate the stored manifest, prompt-template and output-token fingerprints. Their inputs were checked against git history ([methodology §7.5](docs/methodology.md#75-provenance-of-the-committed-runs)); running the experiment again re-collects them instead of reusing them.
- The no-fault control has no baseline window in the traces. With the neutral prompt Opus judges 0.5 s requests as normal from their uniformity alone; a scenario with a before-and-after window would test detection of a change.
- The tool-surface arms remove tools in the harness. Jaeger itself serves all ten, so the result describes which tools an agent needs, not a configuration Jaeger offers today.
- The HotROD mutex is a well-known example. The obfuscated variant and the route-pool scenario (where the textbook answer is wrong) exist to detect recall, but cannot rule it out.
