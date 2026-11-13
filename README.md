# Jaeger AI evaluation

This is a controlled, repeatable evaluation of whether a change to [Jaeger](https://github.com/jaegertracing/jaeger)'s MCP skills improves an AI agent's diagnosis of a trace. It was built for the [AI-assisted trace analysis evaluation project](https://github.com/jaegertracing/jaeger/issues/9135).

**Question.** All six existing evaluation scenarios are error-flag failures. In a *latency* incident, the slow span has no error status, while cheap failed retries elsewhere do. Does a latency skill, added through Jaeger's `skills_dir` with no rebuild, change what an agent concludes?

**Design.** One Jaeger binary is pinned at [`9a67178`](https://github.com/jaegertracing/jaeger/commit/9a67178ab54d5e6b582153ea51de5476b58e6837). Two arms differ only in `skills_dir`. Frozen HotROD traces are replayed into a fresh in-memory Jaeger for every run, so the trace data is identical across runs and the only remaining source of variance is the agent.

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

The labels are derived mechanically from a counterfactual capture: the same load with and without HotROD's DB mutex. They are cross-checked against `get_critical_path` at capture time. See [docs/methodology.md](docs/methodology.md).

| Scenario | Purpose | Expected verdict |
|---|---|---|
| `lock_contention` | latency locus has no error status; errors elsewhere are decoys | `mysql / SQL SELECT`, `resource_contention` |
| `lock_contention_ablated` | span events removed | locus only |
| `lock_contention_obfuscated` | services renamed | locus `accounts-db / SQL SELECT`, `resource_contention` |
| `route_pool_contention` | no mutex; requests queue for frontend's 3 route workers | `frontend / GET /dispatch`, `resource_contention` (not the 0.3 s `mysql` span) |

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

[`results/pipeline_validation/report.md`](results/pipeline_validation/report.md) runs a deterministic agent that reads the skill catalog served by Jaeger and follows whichever procedure it finds. These 24 runs check the whole pipeline: process lifecycle, skill serving from `skills_dir`, recording, scoring and statistics. They do not measure any model.

| Scenario | Arm A (built-in skills) | Arm B (+ latency skill) |
|---|---|---|
| `lock_contention` | 0/3 pass, blames the Redis decoy 3/3 | 3/3 pass, evidence reached at call 5 |
| `lock_contention_ablated` | 0/3 | 3/3 (locus); the lock evidence is never reached, as intended |
| `lock_contention_obfuscated` | 0/3 | 3/3 |
| `route_pool_contention` | 0/3 | locus 3/3, mechanism 0/3: a fixed procedure cannot infer a pool from overlapping spans |

### Claude pilot

[`results/latency_skill_claude_pilot/report.md`](results/latency_skill_claude_pilot/report.md) has 24 runs of `claude-opus-5-5` at medium effort, costing $0.131 per run. Every cell passed 3/3 in both arms. The pilot changed the design in three ways ([methodology §6](docs/methodology.md#6-pilot)):

- **A wrong label.** It caught a scenario I had mislabelled. The model correctly diagnosed HotROD's route worker pool. The scenario was relabelled from a new pool-size counterfactual, not from the model's answers.
- **A flawed skill rule.** It exposed a flaw in skill v1. `get_critical_path` returns sections, and frontend's waiting is split across 13 of them, so "largest segment" picks `mysql`. Skill v2 sums self time per span.
- **A ceiling.** Opus never followed the error-first path, so PASS sits at the ceiling for both arms. This led to adding a smaller model (Haiku) to the full run.

### Full experiment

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

Regenerate the cross-model table from the committed transcripts:

```bash
.venv/bin/python -m jaeger_eval summary latency_skill_haiku latency_skill_opus
```

Re-capture the scenarios from HotROD (optional; overwrites `scenarios/`):

```bash
.venv/bin/python -m jaeger_eval capture
```

## Layout

```
jaeger_eval/          harness: Jaeger lifecycle, MCP client, agents, scoring, statistics, report
  agents/             anthropic (Messages API), ollama (local), scripted (model-free)
scenarios/            frozen OTLP traces + manifests with derived labels
skills/latency/       arm B's installation skill (served under custom/)
experiments/          experiment definitions (TOML)
results/              run transcripts (JSONL), scores.csv, report.md per experiment
patches/              upstream test fixture patch for jaegertracing/jaeger
docs/methodology.md   labels, metrics, statistics, threats to validity
```

## Scope

The project description ([jaegertracing/jaeger#9135](https://github.com/jaegertracing/jaeger/issues/9135)) describes a larger outcome than this sample delivers:

| Project outcome | What this repository has |
|---|---|
| 5–10 deterministic fault scenarios | 2 fault cases (DB lock, route worker pool) in 4 scenarios, two of which transform the lock capture |
| Variations of MCP tool shapes and skill narratives | Skills only: both arms share one tool surface; no tool-shape comparison |
| An open-source evaluation framework | A purpose-built Python harness; the transcripts are JSONL and could be loaded into one |
| A recommended assistant configuration | No accuracy difference between arms on this dataset; the findings concern skill discovery, process cost and tool errors |

## Limitations

- One application and one fault family. A positive result shows that the skill fixes this documented failure mode of the error-first procedure, not that it improves diagnosis in general.
- The scripted agent validates the measurement pipeline only. The model results cover two Claude models at medium effort, one prompt and one scenario capture each. The finding that Haiku never opens the skill also depends on how the built-in catalog is worded at the pinned commit.
- Free-text reasoning is not graded, and Grounded PASS checks citations, not causal support. A correct label citing the slow span passes without the lock marker having been retrieved.
- The 320 committed runs predate the stored manifest, prompt-template and output-token fingerprints. Their inputs were checked against git history ([methodology §7.5](docs/methodology.md#75-provenance-of-the-committed-runs)); running the experiment again re-collects them instead of reusing them.
- The HotROD mutex is a well-known example. The obfuscated variant and the route-pool scenario (where the textbook answer is wrong) exist to detect recall, but cannot rule it out.
