"""Local open-weight models through Ollama's native /api/chat tool calling.

Runs offline at no API cost. `options.seed` and `options.temperature` are
recorded so a local run can be repeated exactly when the backend is
deterministic.
"""

from __future__ import annotations

import asyncio
import json
import os
import urllib.request

from ..mcp_session import ToolSession
from .base import (VERDICT_DESCRIPTION, VERDICT_SCHEMA, VERDICT_TOOL, Agent, Outcome,
                   Recorder)

NUDGE = f"Call `{VERDICT_TOOL}` now with your diagnosis."


def _post(url: str, body: dict) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=600) as resp:
        return json.loads(resp.read())


class OllamaAgent(Agent):
    @property
    def url(self) -> str:
        host = self.settings.extra.get("host") or os.environ.get("OLLAMA_HOST", "http://localhost:11434")
        return host.rstrip("/") + "/api/chat"

    async def run(self, tools: ToolSession, system: str, prompt: str, rec: Recorder) -> Outcome:
        tool_defs = [
            {"type": "function", "function": {"name": t["name"], "description": t["description"],
                                              "parameters": t["input_schema"]}}
            for t in tools.tool_specs()
        ] + [{"type": "function", "function": {"name": VERDICT_TOOL,
                                               "description": VERDICT_DESCRIPTION,
                                               "parameters": VERDICT_SCHEMA}}]
        messages = [{"role": "system", "content": system}, {"role": "user", "content": prompt}]
        options = {k: self.settings.extra[k] for k in ("temperature", "seed", "num_ctx")
                   if k in self.settings.extra}

        outcome, nudged = Outcome(), False
        for turn in range(1, self.settings.max_turns + 1):
            rec.turn = turn
            body = {"model": self.settings.model, "messages": messages, "tools": tool_defs,
                    "stream": False, "options": options}
            data = await asyncio.to_thread(_post, self.url, body)
            msg = data.get("message", {})
            calls = msg.get("tool_calls") or []
            rec.write("model_turn", turn=turn, stop_reason=data.get("done_reason", ""),
                      input_tokens=data.get("prompt_eval_count", 0),
                      output_tokens=data.get("eval_count", 0),
                      cache_read_input_tokens=0, cache_creation_input_tokens=0,
                      text=msg.get("content", ""))
            messages.append(msg)

            if not calls:
                if nudged:
                    outcome.stop = "no_verdict"
                    return outcome
                nudged = True
                rec.write("nudge", turn=turn)
                messages.append({"role": "user", "content": NUDGE})
                continue

            for call in calls:
                fn = call.get("function", {})
                args = fn.get("arguments", {})
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except json.JSONDecodeError:
                        pass
                text, _ = await self.dispatch(tools, rec, fn.get("name", ""), args, outcome)
                messages.append({"role": "tool", "content": text, "tool_name": fn.get("name", "")})
            if outcome.verdict is not None:
                outcome.stop = "verdict"
                return outcome

        outcome.stop = "max_turns"
        return outcome
