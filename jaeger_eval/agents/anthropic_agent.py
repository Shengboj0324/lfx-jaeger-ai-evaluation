"""Claude via the Anthropic Messages API, with a manual tool loop.

A manual loop (rather than the SDK tool runner) is used because the harness
must observe and record every turn and every tool call, and must route calls
to a remote MCP server plus a local `submit_verdict` pseudo-tool.

Deliberately not used:
- server-side refusal `fallbacks`: a fallback would silently swap the model
  under test mid-run and confound the comparison; a refusal is recorded as the
  run's outcome instead.
- sampling parameters: current models reject `temperature`; run-to-run
  variation is measured by repetition, not suppressed.
"""

from __future__ import annotations

import anthropic

from ..mcp_session import ToolSession
from .base import (VERDICT_DESCRIPTION, VERDICT_SCHEMA, VERDICT_TOOL, Agent, Outcome,
                   Recorder)

NUDGE = f"Call `{VERDICT_TOOL}` now with your diagnosis."


class AnthropicAgent(Agent):
    async def run(self, tools: ToolSession, system: str, prompt: str, rec: Recorder) -> Outcome:
        client = anthropic.AsyncAnthropic()
        tool_defs = [*tools.tool_specs(),
                     {"name": VERDICT_TOOL, "description": VERDICT_DESCRIPTION,
                      "input_schema": VERDICT_SCHEMA, "strict": True}]
        messages: list[dict] = [{"role": "user", "content": prompt}]
        params = {"model": self.settings.model, "max_tokens": self.settings.max_tokens,
                  "system": system, "tools": tool_defs,
                  # Caches the stable prefix (tools, system, history) across turns.
                  "cache_control": {"type": "ephemeral"}}
        if self.settings.effort:
            params["output_config"] = {"effort": self.settings.effort}

        outcome, nudged = Outcome(), False
        for turn in range(1, self.settings.max_turns + 1):
            rec.turn = turn
            response = await client.messages.create(messages=messages, **params)
            u = response.usage
            text = "".join(b.text for b in response.content if b.type == "text")
            rec.write("model_turn", turn=turn, stop_reason=response.stop_reason,
                      input_tokens=u.input_tokens, output_tokens=u.output_tokens,
                      cache_read_input_tokens=u.cache_read_input_tokens or 0,
                      cache_creation_input_tokens=u.cache_creation_input_tokens or 0,
                      text=text)
            # Thinking blocks must be replayed unchanged, so append the full content.
            messages.append({"role": "assistant", "content": response.content})

            if response.stop_reason == "pause_turn":
                continue
            if response.stop_reason in ("refusal", "max_tokens"):
                outcome.stop = response.stop_reason
                return outcome

            calls = [b for b in response.content if b.type == "tool_use"]
            if not calls:
                if nudged:
                    outcome.stop = "no_verdict"
                    return outcome
                nudged = True
                rec.write("nudge", turn=turn)
                messages.append({"role": "user", "content": NUDGE})
                continue

            results = []
            for call in calls:
                text, is_error = await self.dispatch(tools, rec, call.name, call.input, outcome)
                results.append({"type": "tool_result", "tool_use_id": call.id,
                                "content": text, "is_error": is_error})
            messages.append({"role": "user", "content": results})
            if outcome.verdict is not None:
                outcome.stop = "verdict"
                return outcome

        outcome.stop = "max_turns"
        return outcome
