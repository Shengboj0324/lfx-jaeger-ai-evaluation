"""Run an experiment: arms x scenarios x repetitions, one fresh Jaeger per run."""

from __future__ import annotations

import hashlib
import json
import platform
import random
import tomllib
from dataclasses import dataclass
from pathlib import Path

from . import __version__
from . import scenario as scenario_module
from .agents import AgentSettings, make_agent
from .agents.base import SYSTEM_PROMPT, Recorder
from .jaeger import JaegerServer
from .mcp_session import ToolSession
from .paths import RESULTS, ROOT, UPSTREAM_SHA
from .scenario import Scenario
from .surfaces import allowed, instructions


@dataclass
class Arm:
    name: str
    skills_dir: Path | None
    description: str = ""
    tool_surface: str = "full"  # see surfaces.SURFACES
    prompt: str = "report"      # see scenario.PROMPT_STYLES


@dataclass
class Experiment:
    name: str
    runs_per_cell: int
    scenarios: list[str]
    arms: list[Arm]
    agent: AgentSettings
    seed: int
    pricing: dict | None = None

    @classmethod
    def load(cls, path: Path) -> "Experiment":
        cfg = tomllib.loads(path.read_text())
        agent = dict(cfg["agent"])
        settings = AgentSettings(
            provider=agent.pop("provider"), model=agent.pop("model", ""),
            max_turns=agent.pop("max_turns", 25), max_tokens=agent.pop("max_tokens", 16000),
            effort=agent.pop("effort", None), extra=agent)
        arms = [Arm(a["name"], ROOT / a["skills_dir"] if a.get("skills_dir") else None,
                    a.get("description", ""), a.get("tool_surface", "full"),
                    a.get("prompt", "report")) for a in cfg["arms"]]
        for arm in arms:  # reject an unknown surface or prompt before anything runs
            allowed(arm.tool_surface)
            scenario_module.prompt_template(arm.prompt)
        return cls(cfg["name"], cfg["runs_per_cell"], cfg["scenarios"], arms, settings,
                   cfg.get("seed", 0), cfg.get("pricing"))

    @property
    def out_dir(self) -> Path:
        return RESULTS / self.name

    def schedule(self) -> list[tuple[int, Arm, str]]:
        """Interleave cells in a seeded random order per repetition.

        Running all of arm A before arm B would confound the arm with time
        (API load, model deployment changes); shuffling within each repetition
        spreads that drift evenly across cells.
        """
        rng = random.Random(self.seed)
        order = []
        for i in range(self.runs_per_cell):
            cells = [(arm, sc) for arm in self.arms for sc in self.scenarios]
            rng.shuffle(cells)
            order += [(i, arm, sc) for arm, sc in cells]
        return order


def _dir_digest(path: Path | None) -> str | None:
    if path is None:
        return None
    h = hashlib.sha256()
    for f in sorted(p for p in path.rglob("*") if p.is_file()):
        h.update(str(f.relative_to(path)).encode())
        h.update(f.read_bytes())
    return h.hexdigest()[:16]


def run_path(exp: Experiment, arm: Arm, scenario: str, i: int) -> Path:
    return exp.out_dir / "runs" / arm.name / scenario / f"run-{i:03d}.jsonl"


def is_complete(path: Path, expect: dict | None = None) -> bool:
    """A run is reusable only if it finished under the configuration now requested.

    `expect` holds meta fields (model, effort, skills and scenario digests) that
    must match; a run recorded under, say, an earlier version of a skill is
    re-run rather than silently mixed into the new arm.
    """
    if not path.exists():
        return False
    events = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    if not events or events[-1].get("type") != "end":
        return False
    meta = next((e for e in events if e["type"] == "meta"), None)
    if expect and (meta is None or any(meta.get(k) != v for k, v in expect.items())):
        return False
    return True


def system_template_digest() -> str:
    return hashlib.sha256(SYSTEM_PROMPT.encode()).hexdigest()[:16]


def prompt_template_digest(style: str = "report") -> str:
    return hashlib.sha256(scenario_module.prompt_template(style).encode()).hexdigest()[:16]


def expected_meta(exp: Experiment, arm: Arm, scenario: str) -> dict:
    """Every input that can change a run's outcome or its scoring.

    Runs recorded before a field existed lack it and are therefore re-run.
    """
    sc = Scenario.load(scenario)
    return {"provider": exp.agent.provider, "model": exp.agent.model, "effort": exp.agent.effort,
            "max_turns": exp.agent.max_turns, "max_tokens": exp.agent.max_tokens,
            "agent_extra": exp.agent.extra, "harness_version": __version__,
            "jaeger_commit": UPSTREAM_SHA, "skills_digest": _dir_digest(arm.skills_dir),
            "scenario_digest": sc.digest, "manifest_digest": sc.manifest_digest,
            "system_template_digest": system_template_digest(),
            "prompt_template_digest": prompt_template_digest(arm.prompt),
            "tool_surface": arm.tool_surface}


async def run_one(exp: Experiment, arm: Arm, scenario_name: str, i: int) -> Path:
    scenario = Scenario.load(scenario_name)
    path = run_path(exp, arm, scenario_name, i)
    rec = Recorder(path)
    rec.write("start", experiment=exp.name, arm=arm.name, scenario=scenario_name, run=i)
    try:
        with JaegerServer(skills_dir=arm.skills_dir) as jaeger:
            doc, t0, t1 = scenario.prepared()
            jaeger.ingest(doc, scenario.trace_ids)
            before = jaeger.tool_call_counts()
            async with ToolSession(allow=allowed(arm.tool_surface)) as tools:
                system = SYSTEM_PROMPT.format(
                    server_instructions=instructions(arm.tool_surface, tools.instructions))
                prompt = scenario.prompt(t0, t1, arm.prompt)
                rec.write("meta", experiment=exp.name, arm=arm.name, scenario=scenario_name,
                          run=i, provider=exp.agent.provider, model=exp.agent.model,
                          effort=exp.agent.effort, max_turns=exp.agent.max_turns,
                          max_tokens=exp.agent.max_tokens,
                          manifest_digest=scenario.manifest_digest,
                          system_template_digest=system_template_digest(),
                          prompt_template_digest=prompt_template_digest(arm.prompt),
                          prompt_style=arm.prompt, tool_surface=arm.tool_surface,
                          agent_extra=exp.agent.extra, pricing=exp.pricing,
                          jaeger_commit=UPSTREAM_SHA,
                          harness_version=__version__, python=platform.python_version(),
                          protocol_version=tools.protocol_version,
                          scenario_digest=scenario.digest, skills_digest=_dir_digest(arm.skills_dir),
                          tool_names=[t.name for t in tools.tools],
                          tool_surface_bytes=tools.surface_bytes(),
                          instructions_bytes=len(tools.instructions.encode()),
                          window=[t0, t1], system=system, prompt=prompt)
                agent = make_agent(exp.agent)
                outcome = await agent.run(tools, system, prompt, rec)
            after = jaeger.tool_call_counts()
        delta = {f"{k[0]}|{k[1]}": after.get(k, 0) - before.get(k, 0) for k in after}
        rec.write("end", stop=outcome.stop, verdict=outcome.verdict,
                  server_tool_calls={k: v for k, v in delta.items() if v})
    except Exception as exc:  # recorded so a crashed run is visible, never silently dropped
        rec.write("end", stop="harness_error", verdict=None, error=repr(exc))
    finally:
        rec.close()
    return path


async def run_experiment(exp: Experiment, resume: bool = True,
                         repetitions: int | None = None) -> None:
    """Run the schedule; `repetitions` limits it to the first N repetitions.

    The schedule of the first N repetitions does not depend on runs_per_cell,
    so a pilot run with a limit is exactly the start of the full experiment
    and is reused, not repeated, when the full experiment resumes.
    """
    exp.out_dir.mkdir(parents=True, exist_ok=True)
    schedule = [c for c in exp.schedule() if repetitions is None or c[0] < repetitions]
    for n, (i, arm, sc) in enumerate(schedule, 1):
        path = run_path(exp, arm, sc, i)
        if resume and is_complete(path, expected_meta(exp, arm, sc)):
            continue
        await run_one(exp, arm, sc, i)
        last = json.loads(path.read_text().splitlines()[-1])
        print(f"[{n}/{len(schedule)}] {arm.name:<20} {sc:<28} run {i:03d}: {last['stop']}",
              flush=True)
