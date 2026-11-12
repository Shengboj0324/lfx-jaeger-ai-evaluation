# Latency skill: arm comparison across models

Arm A serves Jaeger's built-in skills; arm B adds the latency-root-cause skill through `skills_dir` on the same binary. PASS difference with Newcombe's hybrid score interval and a two-sided Fisher exact test.

| Model | Scenario | PASS A | PASS B | B − A (95% CI) | Fisher p | Grounded PASS A / B | Tool calls A → B (median) | Input tokens A → B (mean) | Cost / run A → B | B read the skill |
|---|---|---|---|---|---|---|---|---|---|---|
| claude-haiku-5-5 | lock_contention | 20/20 | 20/20 | +0 pp [-16, +16] | 1 | 20/20 / 20/20 | 10 → 10 | 67,901 → 69,488 | $0.004 → $0.004 | 0/20 |
| claude-haiku-5-5 | lock_contention_ablated | 20/20 | 20/20 | +0 pp [-16, +16] | 1 | 20/20 / 19/20 | 12 → 10 | 86,926 → 77,423 | $0.005 → $0.004 | 0/20 |
| claude-haiku-5-5 | lock_contention_obfuscated | 20/20 | 20/20 | +0 pp [-16, +16] | 1 | 20/20 / 20/20 | 10 → 11 | 74,164 → 79,035 | $0.004 → $0.004 | 0/20 |
| claude-haiku-5-5 | route_pool_contention | 0/20 | 0/20 | +0 pp [-16, +16] | 1 | 0/20 / 0/20 | 13 → 13 | 136,956 → 125,752 | $0.007 → $0.007 | 0/20 |
| claude-opus-5-5 | lock_contention | 20/20 | 20/20 | +0 pp [-16, +16] | 1 | 20/20 / 20/20 | 7 → 9 | 51,998 → 58,058 | $0.101 → $0.115 | 15/20 |
| claude-opus-5-5 | lock_contention_ablated | 20/20 | 20/20 | +0 pp [-16, +16] | 1 | 20/20 / 20/20 | 8 → 10 | 62,120 → 74,878 | $0.108 → $0.125 | 12/20 |
| claude-opus-5-5 | lock_contention_obfuscated | 20/20 | 20/20 | +0 pp [-16, +16] | 1 | 20/20 / 20/20 | 8 → 8 | 52,101 → 54,302 | $0.109 → $0.113 | 10/20 |
| claude-opus-5-5 | route_pool_contention | 20/20 | 20/20 | +0 pp [-16, +16] | 1 | 20/20 / 20/20 | 9 → 8 | 107,988 → 94,408 | $0.179 → $0.170 | 15/20 |

- **claude-haiku-5-5** (medium effort): 160 runs, $0.79; invalid calls A_stock 100/921 (10.9%), B_latency_skill 96/903 (10.6%). Full report: [latency_skill_haiku](latency_skill_haiku/report.md)
- **claude-opus-5-5** (medium effort): 160 runs, $20.38; invalid calls A_stock 0/626 (0.0%), B_latency_skill 0/675 (0.0%). Full report: [latency_skill_opus](latency_skill_opus/report.md)
