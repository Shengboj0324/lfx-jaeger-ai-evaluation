# Tool surface and skill style: main effects across models

Arms are `<tool surface>_<skill style>`. `granular` exposes Jaeger's data-fetching tools, `analytical` its computed views of a trace; both keep discovery and `read_skill`. `strict` skills give numbered steps naming tools, `loose` skills give the goal only. Main effects pool the other factor and every scenario.

## claude-haiku-5-5 (medium effort)

420 runs, $2.13. Full report: [tool_skill_haiku](tool_skill_haiku/report.md).

| Level | PASS (95% CI) | Grounded PASS | Invalid calls | Steps to locus evidence, median of runs that reached it | Tool output bytes / run, mean [95% CI] | Input tokens / run, mean [95% CI] |
|---|---|---|---|---|---|---|
| tools: analytical | 91/210 (43%, 37–50) | 91/210 (43%, 37–50) | 23/2359 (1.0%) | 5 (0/180 never) | 39,547 [38,546, 40,557] | 77,706 [73,725, 81,699] |
| tools: granular | 150/210 (71%, 65–77) | 149/210 (71%, 64–77) | 255/2514 (10.1%) | 5 (0/180 never) | 31,970 [31,089, 32,837] | 94,631 [91,111, 98,313] |
| skill: loose | 120/210 (57%, 50–64) | 120/210 (57%, 50–64) | 150/2430 (6.2%) | 5 (0/180 never) | 35,642 [34,588, 36,720] | 84,499 [80,722, 88,156] |
| skill: strict | 121/210 (58%, 51–64) | 120/210 (57%, 50–64) | 128/2443 (5.2%) | 5 (0/180 never) | 35,875 [34,778, 36,994] | 87,838 [83,834, 91,902] |

| Factor | Comparison | PASS difference (95% CI) | Fisher p | Δ mean tool output bytes (95% CI) | Δ invalid-call rate |
|---|---|---|---|---|---|
| tool surface | granular − analytical | +28 pp [+19, +37] | 8.24e-09 | -7,577 [-8,886, -6,257] | +9.2 pp |
| skill style | strict − loose | +0 pp [-9, +10] | 1 | +234 [-1,291, +1,748] | -0.9 pp |

| Scenario | PASS analytical_loose | PASS analytical_strict | PASS granular_loose | PASS granular_strict |
|---|---|---|---|---|
| lock_contention | 0/15 | 0/15 | 15/15 | 15/15 |
| lock_contention_ablated | 15/15 | 15/15 | 15/15 | 15/15 |
| lock_contention_obfuscated | 0/15 | 0/15 | 15/15 | 15/15 |
| no_fault_control | 0/15 | 0/15 | 0/15 | 0/15 |
| route_pool_contention | 0/15 | 1/15 | 0/15 | 0/15 |
| slow_db_query | 15/15 | 15/15 | 15/15 | 15/15 |
| slow_db_query_obfuscated | 15/15 | 15/15 | 15/15 | 15/15 |

## claude-opus-5-5 (medium effort)

420 runs, $59.95. Full report: [tool_skill_opus](tool_skill_opus/report.md).

| Level | PASS (95% CI) | Grounded PASS | Invalid calls | Steps to locus evidence, median of runs that reached it | Tool output bytes / run, mean [95% CI] | Input tokens / run, mean [95% CI] |
|---|---|---|---|---|---|---|
| tools: analytical | 180/210 (86%, 80–90) | 180/210 (86%, 80–90) | 17/2195 (0.8%) | 6 (0/180 never) | 32,667 [31,896, 33,469] | 87,300 [82,087, 92,690] |
| tools: granular | 180/210 (86%, 80–90) | 180/210 (86%, 80–90) | 0/1973 (0.0%) | 6 (0/180 never) | 27,524 [26,699, 28,392] | 73,554 [71,395, 75,771] |
| skill: loose | 180/210 (86%, 80–90) | 180/210 (86%, 80–90) | 15/2326 (0.6%) | 6 (0/180 never) | 32,314 [31,346, 33,288] | 95,609 [91,062, 100,353] |
| skill: strict | 180/210 (86%, 80–90) | 180/210 (86%, 80–90) | 2/1842 (0.1%) | 6 (0/180 never) | 27,878 [27,230, 28,581] | 65,244 [63,330, 67,262] |

| Factor | Comparison | PASS difference (95% CI) | Fisher p | Δ mean tool output bytes (95% CI) | Δ invalid-call rate |
|---|---|---|---|---|---|
| tool surface | granular − analytical | +0 pp [-7, +7] | 1 | -5,143 [-6,298, -3,995] | -0.8 pp |
| skill style | strict − loose | +0 pp [-7, +7] | 1 | -4,436 [-5,594, -3,243] | -0.5 pp |

| Scenario | PASS analytical_loose | PASS analytical_strict | PASS granular_loose | PASS granular_strict |
|---|---|---|---|---|
| lock_contention | 15/15 | 15/15 | 15/15 | 15/15 |
| lock_contention_ablated | 15/15 | 15/15 | 15/15 | 15/15 |
| lock_contention_obfuscated | 15/15 | 15/15 | 15/15 | 15/15 |
| no_fault_control | 0/15 | 0/15 | 0/15 | 0/15 |
| route_pool_contention | 15/15 | 15/15 | 15/15 | 15/15 |
| slow_db_query | 15/15 | 15/15 | 15/15 | 15/15 |
| slow_db_query_obfuscated | 15/15 | 15/15 | 15/15 | 15/15 |
