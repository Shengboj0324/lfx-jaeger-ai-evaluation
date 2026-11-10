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

- correctness of the locus and of the mechanism class;
- how often the agent chooses the decoy;
- span IDs cited in the verdict that the agent never actually retrieved;
- invalid tool calls, cross-checked against Jaeger's own `jaeger_mcp_tool_calls` metric;
- steps until the evidence first appears (Kaplan–Meier, censored when never reached);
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
- **A ceiling.** Opus never followed the error-first path, so PASS sits at the ceiling for both arms. The full run's informative measures are process and cost.

### Full experiment

[`experiments/latency_skill_claude.toml`](experiments/latency_skill_claude.toml) defines 20 runs × 2 arms × 4 scenarios with skill v2. At the pilot's cost, that is about $21. It has not been run yet.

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
ANTHROPIC_API_KEY=... .venv/bin/python -m jaeger_eval run experiments/latency_skill_claude.toml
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

## Limitations

- One application and one fault family. A positive result shows that the skill fixes this documented failure mode of the error-first procedure, not that it improves diagnosis in general.
- The scripted agent validates the measurement pipeline only. All claims about model behaviour wait for the model runs.
- The HotROD mutex is a well-known example. The obfuscated variant and the route-pool scenario (where the textbook answer is wrong) exist to detect recall, but cannot rule it out.
