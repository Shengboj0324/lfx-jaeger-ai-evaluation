"""Lifecycle of a throwaway, in-memory Jaeger instance.

Every run gets a fresh process so no state (stored traces, MCP sessions,
metric counters) leaks from one run into the next.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from .paths import JAEGER_BIN

QUERY_URL = "http://localhost:16686"
MCP_URL = f"{QUERY_URL}/api/ai/mcp/"
OTLP_URL = "http://localhost:4318/v1/traces"
METRICS_URL = "http://localhost:8888/metrics"

# Minimal all-in-one pipeline: OTLP in, memory storage, query API with MCP.
_CONFIG = """\
service:
  extensions: [jaeger_storage, jaeger_query]
  pipelines:
    traces:
      receivers: [otlp]
      processors: [batch]
      exporters: [jaeger_storage_exporter]
  telemetry:
    resource:
      service.name: jaeger
    metrics:
      level: detailed
      readers:
        - pull:
            exporter:
              prometheus:
                host: localhost
                port: 8888
    logs:
      level: warn

extensions:
  jaeger_query:
    storage:
      traces: mem
    ai:
      mcp: {mcp}
  jaeger_storage:
    backends:
      mem:
        memory:
          max_traces: 100000

receivers:
  otlp:
    protocols:
      grpc:
        endpoint: localhost:4317
      http:
        endpoint: localhost:4318

processors:
  batch:
    timeout: 100ms

exporters:
  jaeger_storage_exporter:
    trace_storage: mem
"""


def render_config(skills_dir: Path | None) -> str:
    mcp = "{}" if skills_dir is None else "{skills_dir: " + json.dumps(str(skills_dir)) + "}"
    return _CONFIG.replace("{mcp}", mcp)


def _get(url: str, timeout: float = 2.0) -> bytes:
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return resp.read()


def _responds(url: str) -> bool:
    """True if anything answers HTTP at `url`; an empty store answers 404."""
    try:
        _get(url, timeout=0.5)
    except urllib.error.HTTPError:
        return True
    except (urllib.error.URLError, OSError):
        return False
    return True


class JaegerServer:
    """Context manager running `jaeger --config <rendered>` until exit."""

    def __init__(self, skills_dir: Path | None = None, log_path: Path | None = None):
        self.skills_dir = skills_dir
        self.log_path = log_path
        self._proc: subprocess.Popen | None = None
        self._tmp: tempfile.TemporaryDirectory | None = None

    def __enter__(self) -> "JaegerServer":
        if not JAEGER_BIN.exists():
            raise FileNotFoundError(f"{JAEGER_BIN} missing; run scripts/fetch_upstream.sh")
        self._assert_ports_free()
        self._tmp = tempfile.TemporaryDirectory(prefix="jaeger-eval-")
        cfg = Path(self._tmp.name) / "config.yaml"
        cfg.write_text(render_config(self.skills_dir))
        log = open(self.log_path or os.devnull, "wb")
        # Without always_off, Jaeger traces its own MCP requests into the same
        # store the agent is investigating, which contaminates the evidence.
        env = {**os.environ, "OTEL_TRACES_SAMPLER": "always_off"}
        self._proc = subprocess.Popen(
            [str(JAEGER_BIN), "--config", str(cfg)], stdout=log, stderr=log, env=env
        )
        try:
            self._wait_ready()
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *exc) -> None:
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self._proc.kill()
                self._proc.wait()
        if self._tmp:
            self._tmp.cleanup()

    @staticmethod
    def _assert_ports_free() -> None:
        if _responds(f"{QUERY_URL}/api/services"):
            raise RuntimeError("port 16686 is already in use; stop the other Jaeger first")

    def _wait_ready(self, timeout: float = 30.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                raise RuntimeError(f"jaeger exited with code {self._proc.returncode}")
            if _responds(f"{QUERY_URL}/api/services") and _responds(METRICS_URL):
                return
            time.sleep(0.2)
        raise TimeoutError("jaeger did not become ready")

    # -- data plane ---------------------------------------------------------

    def ingest(self, otlp_doc: dict, expect_trace_ids: set[str], timeout: float = 15.0) -> None:
        """POST an OTLP JSON request and block until every trace is queryable."""
        body = json.dumps(otlp_doc).encode()
        req = urllib.request.Request(
            OTLP_URL, data=body, headers={"Content-Type": "application/json"}, method="POST"
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            if resp.status != 200:
                raise RuntimeError(f"OTLP ingest returned {resp.status}")
        deadline = time.monotonic() + timeout
        pending = set(expect_trace_ids)
        while pending and time.monotonic() < deadline:
            for tid in list(pending):
                try:
                    _get(f"{QUERY_URL}/api/v3/traces/{tid}")
                    pending.discard(tid)
                except urllib.error.HTTPError:
                    pass
            if pending:
                time.sleep(0.2)
        if pending:
            raise TimeoutError(f"traces not queryable after ingest: {sorted(pending)}")

    def tool_call_counts(self) -> dict[tuple[str, str], float]:
        """Parse `jaeger_mcp_tool_calls` into {(tool, status): count}."""
        text = _get(METRICS_URL).decode()
        counts: dict[tuple[str, str], float] = {}
        for line in text.splitlines():
            if not line.startswith("jaeger_mcp_tool_calls"):
                continue
            labels = dict(re.findall(r'(\w+)="([^"]*)"', line))
            value = float(line.rsplit(" ", 1)[1])
            key = (labels.get("gen_ai_tool_name", ""), labels.get("status", ""))
            counts[key] = counts.get(key, 0.0) + value
        return counts
