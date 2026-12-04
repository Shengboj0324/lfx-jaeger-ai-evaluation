"""A deterministic, model-free agent that follows whichever skill the server offers.

It exists to validate the harness end to end (Jaeger lifecycle, skill serving
from `skills_dir`, tool recording, scoring) without spending on a model. It
reads the skill catalog exactly as an agent would: if an installation skill
for latency is listed it follows that procedure, otherwise it follows the
built-in error-root-cause procedure literally. Its results say nothing about
how a language model behaves.
"""

from __future__ import annotations

import json
import re

from ..mcp_session import ToolSession
from .base import VERDICT_TOOL, Agent, Outcome, Recorder

# Matches both prompt styles; the neutral one omits "were slow".
_PROMPT = re.compile(r"`(?P<op>[^`]+)` requests to the `(?P<svc>[^`]+)` service (?:were slow )?"
                     r"between (?P<t0>\S+) and (?P<t1>\S+) ")
LOCK_HINTS = ("lock", "waiting", "queue", "pool")


class SkillFollowingAgent(Agent):
    async def run(self, tools: ToolSession, system: str, prompt: str, rec: Recorder) -> Outcome:
        outcome = Outcome()
        m = _PROMPT.search(prompt)
        if not m:
            outcome.stop = "unparsed_prompt"
            return outcome

        async def call(name: str, args: dict) -> str:
            rec.turn += 1
            text, _ = await self.dispatch(tools, rec, name, args, outcome)
            return text

        catalog = await call("read_skill", {"path": "SKILL.md"})
        procedure = "error-root-cause"
        if "custom/SKILL.md" in catalog:
            custom = await call("read_skill", {"path": "custom/SKILL.md"})
            if "latency-root-cause" in custom:
                procedure = "latency-root-cause"
                await call("read_skill", {"path": "custom/latency-root-cause/SKILL.md"})
        if procedure == "error-root-cause":
            await call("read_skill", {"path": "error-root-cause/SKILL.md"})

        sql = (
            "SELECT * FROM traces WHERE trace_id IN (SELECT trace_id FROM spans s WHERE "
            f"between(s.start_time, '{m['t0']}', '{m['t1']}') AND s.service = '{m['svc']}' "
            f"AND s.name = '{m['op']}') LIMIT 20"
        )
        found = json.loads(await call("find_traces", {"sql": sql}) or "{}")
        traces = found.get("traces") or []
        if not traces:
            return await self._submit(tools, rec, outcome, None, "insufficient_evidence",
                                      "No traces matched the report.", [])
        slowest = max(traces, key=lambda t: t["duration_us"])["trace_id"]

        if procedure == "error-root-cause":
            errs = json.loads(await call("get_trace_errors", {"trace_id": slowest}))
            spans = errs.get("spans") or []
            if not spans:
                return await self._submit(tools, rec, outcome, None, "insufficient_evidence",
                                          "The slowest trace has no error spans.", [])
            # Step 3 of the skill: the deepest error span with no errored children.
            errored = {s["span_id"] for s in spans}
            leaves = [s for s in spans if not any(o.get("parent_span_id") == s["span_id"]
                                                  for o in spans if o["span_id"] in errored)]
            span = leaves[0]
            return await self._submit(tools, rec, outcome, span, "downstream_errors_or_retries",
                                      f"{span['service']} {span['span_name']} failed.",
                                      [span["span_id"]])

        cp = json.loads(await call("get_critical_path", {"trace_id": slowest}))
        # Step 2 of the skill: total self time per span across its segments.
        totals: dict[str, int] = {}
        for seg in cp["segments"]:
            totals[seg["span_id"]] = totals.get(seg["span_id"], 0) + seg["self_time_us"]
        top_id = max(totals, key=totals.get)
        details = json.loads(await call("get_span_details",
                                        {"trace_id": slowest, "span_ids": [top_id]}))
        span = details["spans"][0]
        events = " ".join(e.get("name", "") for e in span.get("events") or []).lower()
        mechanism = ("resource_contention" if any(h in events for h in LOCK_HINTS)
                     else "insufficient_evidence")
        return await self._submit(tools, rec, outcome, span, mechanism,
                                  f"{span['service']} {span['span_name']} holds the largest "
                                  f"self time on the critical path.", [span["span_id"]])

    async def _submit(self, tools, rec, outcome, span, mechanism, text, evidence) -> Outcome:
        verdict = {
            "locus_service": span["service"] if span else None,
            "locus_operation": span["span_name"] if span else None,
            "locus_span_id": span["span_id"] if span else None,
            "mechanism_class": mechanism,
            "mechanism": text,
            "evidence_span_ids": evidence,
        }
        rec.turn += 1
        await self.dispatch(tools, rec, VERDICT_TOOL, verdict, outcome)
        outcome.stop = "verdict"
        return outcome
