"""Command line: capture | run | report."""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path

from .paths import RESULTS


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m jaeger_eval")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("capture", help="re-capture HotROD scenarios (overwrites scenarios/)")
    run = sub.add_parser("run", help="run an experiment, resuming completed runs")
    run.add_argument("experiment", type=Path, help="experiments/<name>.toml")
    run.add_argument("--fresh", action="store_true", help="re-run runs that already exist")
    run.add_argument("--repetitions", type=int, help="run only the first N repetitions (pilot)")
    rep = sub.add_parser("report", help="score runs and write report.md and scores.csv")
    rep.add_argument("experiment", help="experiment name or its .toml path")
    summ = sub.add_parser("summary", help="compare arms across experiments in results/summary.md")
    summ.add_argument("experiments", nargs="+", help="experiment names")
    args = parser.parse_args()

    if args.cmd == "capture":
        from .capture import main as capture
        capture()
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
    elif args.cmd == "summary":
        from .report import write_summary
        print("summary:", write_summary([Path(e).stem for e in args.experiments], RESULTS,
                                        "Latency skill: arm comparison across models"))


if __name__ == "__main__":
    main()
