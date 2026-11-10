"""Repository locations shared by the capture, run and report stages."""

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UPSTREAM_SHA = (ROOT / "UPSTREAM_SHA").read_text().strip()
UPSTREAM_BIN = ROOT / ".upstream" / "bin"
JAEGER_BIN = UPSTREAM_BIN / "jaeger"
HOTROD_BIN = UPSTREAM_BIN / "hotrod"

SCENARIOS = ROOT / "scenarios"
SKILLS = ROOT / "skills"
EXPERIMENTS = ROOT / "experiments"
RESULTS = ROOT / "results"
