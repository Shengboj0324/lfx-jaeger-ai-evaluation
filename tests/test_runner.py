from jaeger_eval.paths import EXPERIMENTS
from jaeger_eval.runner import Experiment


def test_pilot_is_a_prefix_of_the_full_schedule():
    full = Experiment.load(EXPERIMENTS / "latency_skill_claude.toml")
    short = Experiment.load(EXPERIMENTS / "latency_skill_claude.toml")
    short.runs_per_cell = 3
    key = lambda sched: [(i, arm.name, sc) for i, arm, sc in sched]
    pilot = key(short.schedule())
    assert key(full.schedule())[:len(pilot)] == pilot
    assert len(pilot) == 3 * len(full.arms) * len(full.scenarios)


def test_schedule_interleaves_arms_within_each_repetition():
    exp = Experiment.load(EXPERIMENTS / "latency_skill_claude.toml")
    first = [arm.name for i, arm, _ in exp.schedule() if i == 0]
    assert sorted(set(first)) == ["A_stock", "B_latency_skill"]
    assert first != sorted(first), "cells are shuffled, not run arm by arm"


def test_resume_rejects_runs_from_another_configuration(tmp_path):
    import json
    from jaeger_eval.runner import is_complete
    path = tmp_path / "run.jsonl"
    path.write_text("\n".join(json.dumps(e) for e in [
        {"type": "start"}, {"type": "meta", "model": "m", "skills_digest": "v1"},
        {"type": "end", "stop": "verdict"}]) + "\n")
    assert is_complete(path, {"model": "m", "skills_digest": "v1"})
    assert not is_complete(path, {"model": "m", "skills_digest": "v2"})
    path.write_text(json.dumps({"type": "start"}) + "\n")
    assert not is_complete(path), "an unfinished run is never reused"
