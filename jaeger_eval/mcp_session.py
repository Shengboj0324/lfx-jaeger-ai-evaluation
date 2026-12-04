"""Thin MCP client that measures every tool call it forwards."""

from __future__ import annotations

import contextlib
import json
import time
from dataclasses import dataclass
from typing import Any

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from .jaeger import MCP_URL


@dataclass
class ToolResult:
    text: str
    is_error: bool
    latency_s: float

    @property
    def bytes(self) -> int:
        return len(self.text.encode())


class ToolSession:
    """Async context manager exposing Jaeger's MCP tools to an agent loop."""

    def __init__(self, url: str = MCP_URL, allow: frozenset[str] | None = None):
        self.url = url
        self.allow = allow  # tool names exposed to the agent; None exposes every tool
        self._stack = contextlib.AsyncExitStack()
        self.session: ClientSession | None = None
        self.tools: list[Any] = []
        self.instructions: str = ""
        self.protocol_version: str = ""

    async def __aenter__(self) -> "ToolSession":
        streams = await self._stack.enter_async_context(streamable_http_client(self.url))
        self.session = await self._stack.enter_async_context(ClientSession(streams[0], streams[1]))
        init = await self.session.initialize()
        self.instructions = init.instructions or ""
        self.protocol_version = str(init.protocol_version)
        self.tools = [t for t in (await self.session.list_tools()).tools
                      if self.allow is None or t.name in self.allow]
        return self

    async def __aexit__(self, *exc) -> None:
        await self._stack.aclose()

    def tool_specs(self) -> list[dict]:
        """Tool definitions as plain dicts: name, description, input schema."""
        return [
            {"name": t.name, "description": t.description or "", "input_schema": t.input_schema}
            for t in self.tools
        ]

    def surface_bytes(self) -> int:
        """Size of the static tool surface as served (including output schemas)."""
        full = [t.model_dump(mode="json", exclude_none=True) for t in self.tools]
        return len(json.dumps(full, separators=(",", ":")).encode())

    async def call(self, name: str, arguments: dict) -> ToolResult:
        start = time.monotonic()
        if self.allow is not None and name not in self.allow:
            return ToolResult(f"unknown tool: {name}", True, time.monotonic() - start)
        try:
            res = await self.session.call_tool(name, arguments)
        except Exception as exc:  # transport or protocol failure, not a tool error
            return ToolResult(f"client error: {exc}", True, time.monotonic() - start)
        latency = time.monotonic() - start
        # Forward only `content`; Jaeger repeats the same payload in
        # `structuredContent`, and a typical MCP client passes one copy.
        parts = [c.text for c in (res.content or []) if getattr(c, "type", "") == "text"]
        return ToolResult("\n".join(parts), bool(res.is_error), latency)
