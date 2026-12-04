"""Aggregate scored runs into a Markdown report and a flat CSV."""

from __future__ import annotations

import csv
import json
from collections import defaultdict
from pathlib import Path
from statistics import mean, median

from . import stats
from .paths import SCENARIOS
from .scenario import Scenario
from .scoring import RunScore, load_events, score_experiment


def _pct(k: int, n: int) -> str:
    if n == 0:
        return "–"
    lo, hi = stats.wilson(k, n)
    return f"{k}/{n} ({100 * k / n:.0f}%, {100 * lo:.0f}–{100 * hi:.0f})"


def _mean_ci(xs: list[float]) -> str:
    if not xs:
        return "–"
    lo, hi = stats.bootstrap_ci(xs)
    return f"{mean(xs):,.0f} [{lo:,.0f}, {hi:,.0f}]"


def _km(runs: list[RunScore], attr: str) -> str:
    # A run that never reached the evidence is censored at its last tool call.
    pairs = [(getattr(r, attr), True) if getattr(r, attr) is not None else (r.mcp_calls, False)
             for r in runs]
    med = stats.km_median(pairs)
    censored = sum(not observed for _, observed in pairs)
    return f"{'not reached' if med is None else f'{med:.0f}'} ({censored}/{len(pairs)} censored)"


def _metadata(run_root: Path) -> dict[str, dict]:
    """First `meta` event per arm: the configuration that arm actually ran."""
    out: dict[str, dict] = {}
    for path in sorted(run_root.rglob("run-*.jsonl")):
        meta = next((e for e in load_events(path) if e["type"] == "meta"), None)
        if meta and meta["arm"] not in out:
            out[meta["arm"]] = meta
    return out


def _cells(scores: list[RunScore], arms: list[str], scenarios: list[str]):
    cells = defaultdict(list)
    for s in scores:
        cells[(s.scenario, s.arm)].append(s)
    for sc in scenarios:
        for arm in arms:
            if cells.get((sc, arm)):
                yield sc, arm, cells[(sc, arm)]


def _table(head: list[str], rows: list[list[str]]) -> list[str]:
    return ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)] + \
           ["| " + " | ".join(r) + " |" for r in rows]


def outcome_table(scores, arms, scenarios) -> list[str]:
    rows = []
    for sc, arm, runs in _cells(scores, arms, scenarios):
        n = len(runs)
        loc = [r.locus_correct for r in runs if r.locus_correct is not None]
        mech = [r.mechanism_correct for r in runs if r.mechanism_correct is not None]
        calls = sum(r.mcp_calls for r in runs)
        invalid = sum(r.invalid_calls for r in runs)
        rows.append([
            sc, arm, _pct(sum(r.passed for r in runs), n), _pct(sum(r.grounded_pass for r in runs), n),
            _pct(sum(loc), n) if runs[0].locus_scored else "not scored",
            _pct(sum(mech), n) if runs[0].mechanism_scored else "not scored",
            _pct(sum(r.decoy_hit for r in runs), n),
            _pct(sum(bool(r.hallucinated_ids) for r in runs), n),
            f"{invalid}/{calls} ({100 * invalid / calls:.1f}%)" if calls else "–",
        ])
    return _table(["Scenario", "Arm", "PASS (95% CI)", "Grounded PASS", "Locus correct", "Mechanism correct",
                   "Decoy chosen", "Unsupported IDs", "Invalid calls"], rows)


def process_table(scores, arms, scenarios) -> list[str]:
    rows = []
    for sc, arm, runs in _cells(scores, arms, scenarios):
        labelled = runs[0].evidence_labelled
        calls = [r.mcp_calls for r in runs]
        rows.append([
            sc, arm,
            f"{median(calls):.0f} (sd {stats.sd(calls):.1f})",
            f"{sum(r.repeated_calls for r in runs) / len(runs):.1f}",
            _km(runs, "steps_to_locus_evidence") if labelled else "–",
            _km(runs, "steps_to_mechanism_evidence") if labelled else "–",
            _pct(sum(r.cites_evidence for r in runs), len(runs)) if labelled else "–",
            f"{mean(r.response_bytes for r in runs):,.0f}",
        ])
    return _table(["Scenario", "Arm", "Tool calls, median", "Repeated calls / run",
                   "Steps to locus evidence (KM median)", "Steps to lock evidence (KM median)",
                   "Cites labelled evidence", "Tool output bytes / run"], rows)


def token_table(scores, arms, scenarios) -> list[str]:
    rows = []
    for sc, arm, runs in _cells(scores, arms, scenarios):
        rows.append([
            sc, arm, _mean_ci([r.input_tokens for r in runs]),
            _mean_ci([r.output_tokens for r in runs]),
            f"{median(r.peak_input_tokens for r in runs):,.0f}",
            f"{median(r.turns for r in runs):.0f}",
            f"{100 * sum(r.cache_read_tokens for r in runs) / max(1, sum(r.input_tokens for r in runs)):.0f}%",
            f"${mean(r.cost_usd for r in runs):.3f}" if runs[0].cost_usd is not None else "–",
        ])
    return _table(["Scenario", "Arm", "Input tokens / run, mean [95% CI]",
                   "Output tokens / run, mean [95% CI]", "Peak context, median", "Turns, median",
                   "Input served from cache", "Cost / run"], rows)


def comparison_table(scores: list[RunScore], base: str, treat: str,
                     scenarios: list[str]) -> list[str]:
    head = ["Scenario", f"PASS {treat} − {base} (95% CI)", "Fisher p",
            "Δ median tool calls (95% CI)", "Mann–Whitney p"]
    tokens = any(s.input_tokens for s in scores)
    if tokens:
        head += ["Δ median input tokens (95% CI)", "Mann–Whitney p "]
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for sc in scenarios:
        a = [s for s in scores if s.scenario == sc and s.arm == base]
        b = [s for s in scores if s.scenario == sc and s.arm == treat]
        if not a or not b:
            continue
        ka, kb = sum(s.passed for s in a), sum(s.passed for s in b)
        d, lo, hi = stats.newcombe_diff(ka, len(a), kb, len(b))
        p = stats.fisher_exact(kb, len(b) - kb, ka, len(a) - ka)
        ca, cb = [s.mcp_calls for s in a], [s.mcp_calls for s in b]
        dlo, dhi = stats.bootstrap_diff_ci(ca, cb)
        _, pc = stats.mann_whitney(ca, cb)
        row = [sc, f"{100 * d:+.0f} pp [{100 * lo:+.0f}, {100 * hi:+.0f}]", f"{p:.3g}",
               f"{median(cb) - median(ca):+.0f} [{dlo:+.0f}, {dhi:+.0f}]", f"{pc:.3g}"]
        if tokens:
            ta, tb = [s.input_tokens for s in a], [s.input_tokens for s in b]
            tlo, thi = stats.bootstrap_diff_ci(ta, tb)
            _, pt = stats.mann_whitney(ta, tb)
            row += [f"{median(tb) - median(ta):+,.0f} [{tlo:+,.0f}, {thi:+,.0f}]", f"{pt:.3g}"]
        lines.append("| " + " | ".join(row) + " |")
    return lines


def provenance(run_root: Path) -> str:
    """Check each run's recorded manifest fingerprint against the manifest scored now.

    Reports score with the current manifests; a run recorded under different labels
    would be scored against the wrong ones, so a mismatch is an error. Runs recorded
    before the fingerprint existed (harness 0.1.0) cannot be checked here.
    """
    checked = legacy = 0
    current: dict[str, str] = {}
    for path in sorted(run_root.glob("*/*/run-*.jsonl")):
        meta = next((json.loads(line) for line in path.read_text().splitlines()
                     if '"type": "meta"' in line), None)
        if meta is None:
            continue
        sc = meta["scenario"]
        if sc not in current:
            current[sc] = Scenario.load(sc).manifest_digest
        if "manifest_digest" not in meta:
            legacy += 1
        elif meta["manifest_digest"] != current[sc]:
            raise ValueError(f"{path}: recorded under manifest {meta['manifest_digest']}, "
                             f"current manifest is {current[sc]}")
        else:
            checked += 1
    if legacy:
        lead = (f"{checked} runs carry a manifest fingerprint matching the current manifest; "
                if checked else "No run carries a manifest fingerprint: ")
        return (f"Manifest provenance: {lead}{legacy} were recorded by harness 0.1.0, before "
                f"fingerprints were stored. Methodology §7.5 records how their inputs were checked.")
    return f"Manifest provenance: all {checked} runs match the current scenario manifests."


def factors(arms: list[str]) -> tuple[list[str], list[str]] | None:
    """Levels of a 2x2 design whose arms are named `<tool surface>_<skill style>`."""
    parts = [a.split("_", 1) for a in arms]
    if len(arms) != 4 or any(len(p) != 2 for p in parts):
        return None
    surfaces, styles = sorted({p[0] for p in parts}), sorted({p[1] for p in parts})
    if len(surfaces) != 2 or len(styles) != 2:
        return None
    return surfaces, styles


def _level_row(label: str, runs: list[RunScore]) -> list[str]:
    calls = sum(r.mcp_calls for r in runs)
    invalid = sum(r.invalid_calls for r in runs)
    reached = [r.steps_to_locus_evidence for r in runs if r.steps_to_locus_evidence is not None]
    labelled = [r for r in runs if r.evidence_labelled]
    return [label, _pct(sum(r.passed for r in runs), len(runs)),
            _pct(sum(r.grounded_pass for r in runs), len(runs)),
            f"{invalid}/{calls} ({100 * invalid / calls:.1f}%)" if calls else "–",
            f"{median(reached):.0f} ({len(labelled) - len(reached)}/{len(labelled)} never)"
            if labelled and reached else "–",
            _mean_ci([r.response_bytes for r in runs]),
            _mean_ci([r.input_tokens for r in runs]) if any(r.input_tokens for r in runs) else "–"]


def factorial_tables(scores: list[RunScore], surfaces: list[str], styles: list[str],
                     scenarios: list[str]) -> list[str]:
    """Main effects of the tool surface and the skill style, and PASS per arm and scenario.

    The design is balanced (every arm runs every scenario equally often), so the
    pooled main-effect comparisons do not mix scenarios differently between levels.
    """
    head = ["Level", "PASS (95% CI)", "Grounded PASS", "Invalid calls",
            "Steps to locus evidence, median of runs that reached it",
            "Tool output bytes / run, mean [95% CI]", "Input tokens / run, mean [95% CI]"]
    rows = []
    for i, levels in ((0, surfaces), (1, styles)):
        for level in levels:
            runs = [s for s in scores if s.arm.split("_", 1)[i] == level]
            rows.append(_level_row(("tools: " if i == 0 else "skill: ") + level, runs))
    md = _table(head, rows) + [""]

    diff_head = ["Factor", "Comparison", "PASS difference (95% CI)", "Fisher p",
                 "Δ mean tool output bytes (95% CI)", "Δ invalid-call rate"]
    diff_rows = []
    for i, (lo_level, hi_level), name in ((0, surfaces, "tool surface"), (1, styles, "skill style")):
        a = [s for s in scores if s.arm.split("_", 1)[i] == lo_level]
        b = [s for s in scores if s.arm.split("_", 1)[i] == hi_level]
        ka, kb = sum(s.passed for s in a), sum(s.passed for s in b)
        d, lo, hi = stats.newcombe_diff(ka, len(a), kb, len(b))
        p = stats.fisher_exact(kb, len(b) - kb, ka, len(a) - ka)
        ba, bb = [s.response_bytes for s in a], [s.response_bytes for s in b]
        blo, bhi = stats.bootstrap_diff_ci(ba, bb, stat=mean)
        rate = lambda runs: sum(s.invalid_calls for s in runs) / max(1, sum(s.mcp_calls for s in runs))
        diff_rows.append([name, f"{hi_level} − {lo_level}",
                          f"{100 * d:+.0f} pp [{100 * lo:+.0f}, {100 * hi:+.0f}]", f"{p:.3g}",
                          f"{mean(bb) - mean(ba):+,.0f} [{blo:+,.0f}, {bhi:+,.0f}]",
                          f"{100 * (rate(b) - rate(a)):+.1f} pp"])
    md += _table(diff_head, diff_rows) + [""]

    arms = [f"{su}_{st}" for su in surfaces for st in styles]
    rows = []
    for sc in scenarios:
        row = [sc]
        for arm in arms:
            runs = [s for s in scores if s.scenario == sc and s.arm == arm]
            row.append(f"{sum(r.passed for r in runs)}/{len(runs)}" if runs else "–")
        rows.append(row)
    md += _table(["Scenario", *[f"PASS {a}" for a in arms]], rows)
    return md


def write_report(out_dir: Path, title: str = "") -> Path:
    run_root = out_dir / "runs"
    scores = score_experiment(run_root, SCENARIOS)
    if not scores:
        raise FileNotFoundError(f"no runs under {run_root}")
    arms = sorted({s.arm for s in scores})
    scenarios = list(dict.fromkeys(s.scenario for s in sorted(scores, key=lambda s: s.scenario)))
    metas = _metadata(run_root)
    any_meta = next(iter(metas.values()), {})

    with open(out_dir / "scores.csv", "w", newline="") as fh:
        rows = [s.row() for s in scores]
        writer = csv.DictWriter(fh, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        for r in rows:
            writer.writerow({k: json.dumps(v) if isinstance(v, (list, dict)) else v
                             for k, v in r.items()})

    stops = defaultdict(int)
    for s in scores:
        stops[s.stop] += 1
    md = [f"# {title or out_dir.name}", "",
          "Generated by `python -m jaeger_eval report`; every number below is recomputed from "
          "the run transcripts in `runs/`.", "",
          "## Configuration", "",
          "| | |", "|---|---|",
          f"| Agent | {any_meta.get('provider', '')} {any_meta.get('model', '')} "
          f"(effort: {any_meta.get('effort') or 'default'}, max turns: {any_meta.get('max_turns')}) |",
          f"| Jaeger commit | `{any_meta.get('jaeger_commit', '')}` |",
          f"| MCP protocol | {any_meta.get('protocol_version', '')} |",
          f"| Runs | {len(scores)} ({', '.join(f'{k}: {v}' for k, v in sorted(stops.items()))}) |"]
    costs = [s.cost_usd for s in scores if s.cost_usd is not None]
    if costs:
        price = any_meta["pricing"]
        md.append(f"| API cost | ${sum(costs):.2f} total, ${mean(costs):.3f} per run "
                  f"(at ${price['input']}/${price['output']} per MTok in/out, "
                  f"${price['cache_read']} cache read, ${price['cache_write']} cache write; "
                  f"{price.get('source', '')}) |")
    md.append("")
    md += ["| Arm | Skills digest | Tool surface (bytes) | Server instructions (bytes) |",
           "|---|---|---|---|"]
    for arm in arms:
        m = metas.get(arm, {})
        md.append(f"| {arm} | {m.get('skills_digest') or 'built-in only'} | "
                  f"{m.get('tool_surface', 'full')} ({m.get('tool_surface_bytes', '–')}) | "
                  f"{m.get('instructions_bytes', '–')} |")
    md += ["", provenance(run_root), ""]
    md += ["## Outcomes", "",
           "Proportions show k/n (%, Wilson 95% interval). *PASS* scores the labels only. "
           "*Grounded PASS* also requires that every span ID the verdict cites appeared in a tool "
           "response, and, where the scenario labels evidence spans, that one of them is cited. "
           "*Unsupported IDs*: the verdict cites a "
           "span ID that no tool response in that run contained. *Invalid calls*: tool calls that "
           "returned an error, excluding the built-in catalog's `custom/SKILL.md` link on a server "
           "with no installation skills.", ""]
    md += outcome_table(scores, arms, scenarios)
    md += ["", "## Process", "",
           "Steps count tool calls in order. Repeated calls repeat an earlier (tool, arguments) "
           "pair exactly.", ""]
    md += process_table(scores, arms, scenarios)
    if any(s.input_tokens for s in scores):
        md += ["", "## Context usage", "",
               "Input tokens include cached prefix tokens, i.e. the full context sent each turn.", ""]
        md += token_table(scores, arms, scenarios)
    design = factors(arms)
    if design:
        md += ["", "## Tool surface × skill style", "",
               "Main effects pool the two levels of the other factor and every scenario; the "
               "design is balanced. PASS difference with Newcombe's hybrid score interval and a "
               "two-sided Fisher exact test; the byte difference with a bootstrap interval "
               "(10,000 resamples).", ""]
        md += factorial_tables(scores, *design, scenarios)
    if len(arms) == 2:
        md += ["", f"## {arms[1]} vs {arms[0]}", "",
               "PASS difference with Newcombe's hybrid score interval and two-sided Fisher exact "
               "test; medians compared with a bootstrap interval (10,000 resamples) and the "
               "Mann–Whitney U test.", ""]
        md += comparison_table(scores, arms[0], arms[1], scenarios)
    md += ["", "## Skills read", ""]
    for arm in arms:
        paths = defaultdict(int)
        for s in scores:
            if s.arm == arm:
                for p in set(s.skills_read):
                    paths[p] += 1
        n = sum(1 for s in scores if s.arm == arm)
        listing = ", ".join(f"`{p}` {k}/{n}" for p, k in sorted(paths.items())) or "none"
        md.append(f"- **{arm}**: {listing}")
    path = out_dir / "report.md"
    path.write_text("\n".join(md) + "\n")
    return path


def write_summary(names: list[str], results_root: Path, title: str) -> Path:
    """One table across experiments (models): the arm comparison per scenario."""
    head = ["Model", "Scenario", "PASS A", "PASS B", "B − A (95% CI)", "Fisher p",
            "Grounded PASS A / B",
            "Tool calls A → B (median)", "Input tokens A → B (mean)", "Cost / run A → B",
            "B read the skill"]
    rows, totals = [], []
    for name in names:
        run_root = results_root / name / "runs"
        scores = score_experiment(run_root, SCENARIOS)
        meta = next(iter(_metadata(run_root).values()))
        arms = sorted({s.arm for s in scores})
        base, treat = arms[0], arms[1]
        scenarios = sorted({s.scenario for s in scores})
        for sc in scenarios:
            a = [s for s in scores if s.scenario == sc and s.arm == base]
            b = [s for s in scores if s.scenario == sc and s.arm == treat]
            ka, kb = sum(s.passed for s in a), sum(s.passed for s in b)
            d, lo, hi = stats.newcombe_diff(ka, len(a), kb, len(b))
            p = stats.fisher_exact(kb, len(b) - kb, ka, len(a) - ka)
            read = sum(any("latency-root-cause" in x for x in s.skills_read) for s in b)
            cost = lambda runs: (f"${mean(s.cost_usd for s in runs):.3f}"
                                 if runs[0].cost_usd is not None else "–")
            rows.append([
                meta["model"], sc, f"{ka}/{len(a)}", f"{kb}/{len(b)}",
                f"{100 * d:+.0f} pp [{100 * lo:+.0f}, {100 * hi:+.0f}]", f"{p:.3g}",
                f"{sum(s.grounded_pass for s in a)}/{len(a)} / {sum(s.grounded_pass for s in b)}/{len(b)}",
                f"{median(s.mcp_calls for s in a):.0f} → {median(s.mcp_calls for s in b):.0f}",
                f"{mean(s.input_tokens for s in a):,.0f} → {mean(s.input_tokens for s in b):,.0f}",
                f"{cost(a)} → {cost(b)}", f"{read}/{len(b)}",
            ])
        calls = {arm: sum(s.mcp_calls for s in scores if s.arm == arm) for arm in arms}
        invalid = {arm: sum(s.invalid_calls for s in scores if s.arm == arm) for arm in arms}
        spent = sum(s.cost_usd or 0 for s in scores)
        totals.append(f"- **{meta['model']}** ({meta.get('effort') or 'default'} effort): "
                      f"{len(scores)} runs, ${spent:.2f}; invalid calls "
                      + ", ".join(f"{arm} {invalid[arm]}/{calls[arm]} "
                                  f"({100 * invalid[arm] / max(calls[arm], 1):.1f}%)" for arm in arms)
                      + f". Full report: [{name}]({name}/report.md)")
    md = [f"# {title}", "",
          "Arm A serves Jaeger's built-in skills; arm B adds the latency-root-cause skill through "
          "`skills_dir` on the same binary. PASS difference with Newcombe's hybrid score interval "
          "and a two-sided Fisher exact test.", "",
          *_table(head, rows), "", *totals, ""]
    out = results_root / "summary.md"
    out.write_text("\n".join(md))
    return out


def write_factorial_summary(names: list[str], results_root: Path, title: str,
                            out_name: str) -> Path:
    """The tool surface x skill style tables of several experiments (models)."""
    md = [f"# {title}", "",
          "Arms are `<tool surface>_<skill style>`. `granular` exposes Jaeger's data-fetching "
          "tools, `analytical` its computed views of a trace; both keep discovery and "
          "`read_skill`. `strict` skills give numbered steps naming tools, `loose` skills give "
          "the goal only. Main effects pool the other factor and every scenario.", ""]
    for name in names:
        run_root = results_root / name / "runs"
        scores = score_experiment(run_root, SCENARIOS)
        meta = next(iter(_metadata(run_root).values()))
        arms = sorted({s.arm for s in scores})
        design = factors(arms)
        if not design:
            raise ValueError(f"{name}: arms {arms} are not a 2x2 design")
        scenarios = list(dict.fromkeys(s.scenario for s in sorted(scores, key=lambda s: s.scenario)))
        spent = sum(s.cost_usd or 0 for s in scores)
        md += [f"## {meta['model']} ({meta.get('effort') or 'default'} effort)", "",
               f"{len(scores)} runs, ${spent:.2f}. Full report: [{name}]({name}/report.md).", ""]
        md += factorial_tables(scores, *design, scenarios) + [""]
    out = results_root / out_name
    out.write_text("\n".join(md))
    return out
