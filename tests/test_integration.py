"""End-to-end run against the real Jaeger binary (skipped if it is not built)."""

import asyncio
import json

import pytest

from jaeger_eval.paths import JAEGER_BIN, SCENARIOS
from jaeger_eval.runner import Arm, Experiment, run_one
from jaeger_eval.agents import AgentSettings
from jaeger_eval.paths import SKILLS
from jaeger_eval.scoring import load_events, score_run

pytestmark = pytest.mark.skipif(not JAEGER_BIN.exists(), reason="run scripts/fetch_upstream.sh")


@pytest.fixture
def experiment(tmp_path, monkeypatch):
    monkeypatch.setattr("jaeger_eval.runner.RESULTS", tmp_path)
    return Experiment("it", 1, ["lock_contention"],
                      [Arm("A", None), Arm("B", SKILLS / "latency")],
                      AgentSettings(provider="scripted"), 0)


def test_skills_dir_changes_the_procedure_and_the_outcome(experiment):
    manifest = json.loads((SCENARIOS / "lock_contention" / "manifest.json").read_text())
    scores = {}
    for arm in experiment.arms:
        path = asyncio.run(run_one(experiment, arm, "lock_contention", 0))
        events = load_events(path)
        assert events[-1]["stop"] == "verdict"
        scores[arm.name] = score_run(events, manifest)

    a, b = scores["A"], scores["B"]
    assert a.decoy_hit and not a.passed
    assert b.passed and b.cites_evidence and not b.hallucinated_ids
    assert "custom/latency-root-cause/SKILL.md" in b.skills_read
    # The server's own counters agree with what the client recorded.
    assert a.server_error_calls == a.error_calls
    assert b.server_error_calls == b.error_calls == 0
