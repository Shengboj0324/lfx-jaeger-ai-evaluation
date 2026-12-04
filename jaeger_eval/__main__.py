"""Command line: capture | run | report | export | summary."""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path

from .paths import RESULTS


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m jaeger_eval")
    sub = parser.add_subparsers(dest="cmd", required=True)
    cap = sub.add_parser("capture", help="re-capture HotROD scenarios (overwrites scenarios/)")
    cap.add_argument("--extra", action="store_true",
                     help="capture only slow_db_query(_obfuscated) and no_fault_control")
    run = sub.add_parser("run", help="run an experiment, resuming completed runs")
    run.add_argument("experiment", type=Path, help="experiments/<name>.toml")
    run.add_argument("--fresh", action="store_true", help="re-run runs that already exist")
    run.add_argument("--repetitions", type=int, help="run only the first N repetitions (pilot)")
    rep = sub.add_parser("report", help="score runs and write report.md and scores.csv")
    rep.add_argument("experiment", help="experiment name or its .toml path")
    exp = sub.add_parser("export", help="write runs as OTLP/JSON Lines traces with OpenInference attributes")
    exp.add_argument("experiment", help="experiment name or its .toml path")
    exp.add_argument("--out", type=Path, help="default: results/<name>/trajectories.otlp.jsonl")
    summ = sub.add_parser("summary", help="compare arms across experiments in results/summary.md")
    summ.add_argument("experiments", nargs="+", help="experiment names")
    summ.add_argument("--factorial", metavar="FILE",
                      help="write the tool surface x skill style tables to results/FILE")
    args = parser.parse_args()

    if args.cmd == "capture":
        from .capture import main, main_extra
        (main_extra if args.extra else main)()
    elif args.cmd == "run":
        from .report import write_report
        from .runner import Experiment, run_experiment
        exp = Experiment.load(args.experiment)
        asyncio.run(run_experiment(exp, resume=not args.fresh, repetitions=args.repetitions))
        print("report:", write_report(exp.out_dir))
    elif args.cmd == "report":
        from .report import write_report
        name = Path(args.experiment).stem
        print("report:", write_report(RESULTS / name))
    elif args.cmd == "export":
        from .export import export_experiment
        name = Path(args.experiment).stem
        out = args.out or RESULTS / name / "trajectories.otlp.jsonl"
        print(f"{export_experiment(RESULTS / name / 'runs', out)} runs exported to {out}")
    elif args.cmd == "summary" and args.factorial:
        from .report import write_factorial_summary
        print("summary:", write_factorial_summary(
            [Path(e).stem for e in args.experiments], RESULTS,
            "Tool surface and skill style: main effects across models", args.factorial))
    elif args.cmd == "summary":
        from .report import write_summary
        print("summary:", write_summary([Path(e).stem for e in args.experiments], RESULTS,
                                        "Latency skill: arm comparison across models"))


if __name__ == "__main__":
    main()
