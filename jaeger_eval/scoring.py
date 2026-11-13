"""Score one run transcript against its scenario manifest.

Only discrete labels are scored: the locus (service and operation) and the
mechanism class. Free-text explanations are recorded but never graded.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .agents.base import validate_verdict


def _norm(s: str | None) -> str:
    return (s or "").strip().lower()


def markers_of(expected: dict) -> list[str]:
    return expected.get("evidence_markers") or []


def _is_catalog_probe(call: dict) -> bool:
    # The built-in catalog links to custom/SKILL.md and says the file may not
    # exist. Following that link on a server without skills_dir is the catalog
    # working as designed, not an agent mistake, so it is counted separately.
    return call["name"] == "read_skill" and _norm(call["arguments"].get("path")) == "custom/skill.md"


@dataclass
class RunScore:
    experiment: str
    arm: str
    scenario: str
    run: int
    stop: str
    has_verdict: bool
    locus_scored: bool
    mechanism_scored: bool
    evidence_labelled: bool
    locus_correct: bool | None
    mechanism_correct: bool | None
    passed: bool
    grounded_pass: bool
    score: int
    max_score: int
    decoy_hit: bool
    hallucinated_ids: list[str]
    cites_evidence: bool
    mcp_calls: int
    error_calls: int
    invalid_calls: int
    catalog_probe_misses: int
    repeated_calls: int
    steps_to_locus_evidence: int | None
    steps_to_mechanism_evidence: int | None
    turns: int
    input_tokens: int
    output_tokens: int
    peak_input_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    cost_usd: float | None
    response_bytes: int
    skills_read: list[str] = field(default_factory=list)
    server_error_calls: float = 0.0
    verdict: dict | None = None

    def row(self) -> dict:
        return asdict(self)


def load_events(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def score_run(events: list[dict], manifest: dict) -> RunScore:
    # `start` is written before anything can fail; `meta` only once Jaeger is up.
    meta = {**next(e for e in events if e["type"] == "start"),
            **next((e for e in events if e["type"] == "meta"), {})}
    end = events[-1] if events[-1]["type"] == "end" else {"stop": "incomplete", "verdict": None}
    calls = [e for e in events if e["type"] == "tool_call"]
    turns = [e for e in events if e["type"] == "model_turn"]
    verdict = end.get("verdict")
    stop = end["stop"]
    if verdict is not None and validate_verdict(verdict) is not None:
        # Agents only record verdicts that passed validation; this guards transcripts
        # produced elsewhere, which would otherwise be scored on malformed fields.
        verdict, stop = None, "invalid_verdict"
    expected = manifest["expected"]
    decoy = manifest.get("decoy") or {}

    locus_ok = mech_ok = None
    if verdict is not None:
        if expected.get("locus") is not None:
            locus_ok = (_norm(verdict["locus_service"]) == _norm(expected["locus"]["service"]) and
                        _norm(verdict["locus_operation"]) == _norm(expected["locus"]["operation"]))
        mech = expected.get("mechanism")
        if mech is not None:
            cls = verdict["mechanism_class"]
            mech_ok = (cls in mech["accept"]) if "accept" in mech else (cls not in mech["reject"])
    scored = [x for x, scorable in ((locus_ok, expected.get("locus")),
                                    (mech_ok, expected.get("mechanism"))) if scorable is not None]
    max_score = len(scored)
    score = sum(bool(x) for x in scored)
    passed = verdict is not None and score == max_score

    # Only successful responses count as retrieved evidence: an error message that
    # echoes the requested ID (e.g. "span e1 not found") retrieved nothing.
    seen_text = "\n".join(c["text"] for c in calls if not c["is_error"])
    cited = [verdict.get("locus_span_id")] + list(verdict.get("evidence_span_ids") or []) if verdict else []
    hallucinated = sorted({i for i in cited if i and i not in seen_text})
    evidence = set(expected.get("evidence_span_ids") or [])
    cites = bool(verdict) and bool(evidence & set(verdict.get("evidence_span_ids") or []))
    # PASS scores the labels only. Grounded PASS also requires that every span ID the
    # verdict cites appeared in a successful tool response of the run, and, where the
    # scenario labels evidence spans, that the verdict cites at least one of them. It is
    # a citation check: it does not test whether the cited spans support the mechanism.
    grounded = passed and not hallucinated and (cites or not (evidence or markers_of(expected)))

    def first_call(pred) -> int | None:
        for k, c in enumerate(calls, 1):
            if not c["is_error"] and pred(c["text"]):
                return k
        return None

    markers = expected.get("evidence_markers") or []
    seen_args: set[str] = set()
    repeated = 0
    for c in calls:
        key = c["name"] + json.dumps(c["arguments"], sort_keys=True)
        repeated += key in seen_args
        seen_args.add(key)

    probes = sum(1 for c in calls if c["is_error"] and _is_catalog_probe(c))
    errors = sum(1 for c in calls if c["is_error"])
    invalid_verdicts = sum(1 for e in events if e["type"] == "verdict_call" and e.get("error"))
    inputs = [t["input_tokens"] + t["cache_read_input_tokens"] + t["cache_creation_input_tokens"]
              for t in turns]
    cache_read = sum(t["cache_read_input_tokens"] for t in turns)
    cache_write = sum(t["cache_creation_input_tokens"] for t in turns)
    uncached = sum(t["input_tokens"] for t in turns)
    output = sum(t["output_tokens"] for t in turns)
    price = meta.get("pricing")
    cost = None
    if price:
        cost = (uncached * price["input"] + cache_read * price["cache_read"]
                + cache_write * price["cache_write"] + output * price["output"]) / 1e6
    server_errors = sum(v for k, v in (end.get("server_tool_calls") or {}).items()
                        if k.endswith("|error"))

    return RunScore(
        experiment=meta["experiment"], arm=meta["arm"], scenario=meta["scenario"], run=meta["run"],
        stop=stop, has_verdict=verdict is not None,
        locus_scored=expected.get("locus") is not None,
        mechanism_scored=expected.get("mechanism") is not None,
        evidence_labelled=bool(evidence or markers),
        locus_correct=locus_ok, mechanism_correct=mech_ok, passed=passed, grounded_pass=grounded,
        score=score, max_score=max_score,
        decoy_hit=bool(verdict) and (_norm(verdict["locus_service"]) in map(_norm, decoy.get("services", []))
                                     or verdict["mechanism_class"] == decoy.get("mechanism_class")),
        hallucinated_ids=hallucinated,
        cites_evidence=cites,
        mcp_calls=len(calls), error_calls=errors,
        invalid_calls=errors - probes + invalid_verdicts, catalog_probe_misses=probes,
        repeated_calls=repeated,
        steps_to_locus_evidence=first_call(lambda t: any(e in t for e in evidence)) if evidence else None,
        steps_to_mechanism_evidence=first_call(lambda t: any(m in t for m in markers)) if markers else None,
        turns=len(turns), input_tokens=sum(inputs),
        output_tokens=output,
        peak_input_tokens=max(inputs, default=0),
        cache_read_tokens=cache_read, cache_write_tokens=cache_write, cost_usd=cost,
        response_bytes=sum(c["bytes"] for c in calls),
        skills_read=[c["arguments"].get("path", "") for c in calls
                     if c["name"] == "read_skill" and not c["is_error"]],
        server_error_calls=server_errors,
        verdict=verdict,
    )


def score_experiment(run_root: Path, scenarios_root: Path) -> list[RunScore]:
    manifests: dict[str, dict] = {}
    scores = []
    for path in sorted(run_root.rglob("run-*.jsonl")):
        events = load_events(path)
        start = next((e for e in events if e["type"] == "start"), None)
        if start is None:
            continue
        sc = start["scenario"]
        if sc not in manifests:
            manifests[sc] = json.loads((scenarios_root / sc / "manifest.json").read_text())
        scores.append(score_run(events, manifests[sc]))
    return scores

