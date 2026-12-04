from jaeger_eval.paths import EXPERIMENTS
from jaeger_eval.runner import Experiment


def test_pilot_is_a_prefix_of_the_full_schedule():
    full = Experiment.load(EXPERIMENTS / "latency_skill_opus.toml")
    short = Experiment.load(EXPERIMENTS / "latency_skill_opus.toml")
    short.runs_per_cell = 3
    key = lambda sched: [(i, arm.name, sc) for i, arm, sc in sched]
    pilot = key(short.schedule())
    assert key(full.schedule())[:len(pilot)] == pilot
    assert len(pilot) == 3 * len(full.arms) * len(full.scenarios)


def test_schedule_interleaves_arms_within_each_repetition():
    exp = Experiment.load(EXPERIMENTS / "latency_skill_opus.toml")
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


def test_resume_compares_every_outcome_input():
    import tomllib
    from jaeger_eval.runner import Arm, expected_meta
    exp = Experiment.load(EXPERIMENTS / "latency_skill_opus.toml")
    meta = expected_meta(exp, exp.arms[0], "lock_contention")
    for key in ("provider", "max_tokens", "harness_version", "manifest_digest",
                "system_template_digest", "prompt_template_digest", "scenario_digest",
                "skills_digest"):
        assert key in meta, key
    exp.agent.max_tokens += 1
    assert expected_meta(exp, exp.arms[0], "lock_contention")["max_tokens"] != meta["max_tokens"]


def test_resume_fingerprint_covers_user_prompt(monkeypatch):
    from jaeger_eval import scenario
    from jaeger_eval.runner import expected_meta
    exp = Experiment.load(EXPERIMENTS / "latency_skill_haiku.toml")
    before = expected_meta(exp, exp.arms[0], "lock_contention")
    monkeypatch.setattr(scenario, "PROMPT", "Give only a guess. " + scenario.PROMPT)
    assert expected_meta(exp, exp.arms[0], "lock_contention") != before


def test_manifest_fingerprint_covers_labels(tmp_path):
    import json, shutil
    from jaeger_eval.paths import SCENARIOS
    from jaeger_eval.scenario import Scenario
    shutil.copytree(SCENARIOS / "lock_contention", tmp_path / "lock_contention")
    before = Scenario.load("lock_contention", tmp_path)
    m = json.loads((tmp_path / "lock_contention" / "manifest.json").read_text())
    m["expected"]["locus"]["operation"] = "something else"
    (tmp_path / "lock_contention" / "manifest.json").write_text(json.dumps(m))
    after = Scenario.load("lock_contention", tmp_path)
    assert after.digest == before.digest, "traces unchanged"
    assert after.manifest_digest != before.manifest_digest


def test_report_rejects_runs_scored_against_a_changed_manifest(tmp_path):
    import json
    import pytest
    from jaeger_eval.report import provenance
    run = tmp_path / "A" / "lock_contention" / "run-000.jsonl"
    run.parent.mkdir(parents=True)
    run.write_text(json.dumps({"type": "meta", "scenario": "lock_contention", "manifest_digest": "stale"}) + "\n")
    with pytest.raises(ValueError, match="recorded under manifest stale"):
        provenance(tmp_path)


def test_prompt_style_is_per_arm_and_fingerprinted(tmp_path):
    import pytest
    from jaeger_eval.runner import Arm, expected_meta
    from jaeger_eval.scenario import Scenario
    exp = Experiment.load(EXPERIMENTS / "latency_skill_haiku.toml")
    report = expected_meta(exp, Arm("a", None), "no_fault_control")
    neutral = expected_meta(exp, Arm("b", None, prompt="neutral"), "no_fault_control")
    assert report["prompt_template_digest"] != neutral["prompt_template_digest"]
    text = Scenario.load("no_fault_control").prompt("t0", "t1", "neutral")
    assert "slow" not in text and "whether the traces show a performance problem" in text
    bad = tmp_path / "bad.toml"
    bad.write_text((EXPERIMENTS / "latency_skill_haiku.toml").read_text().replace(
        'name = "A_stock"', 'name = "A_stock"\nprompt = "leading"'))
    with pytest.raises(ValueError):
        Experiment.load(bad)
