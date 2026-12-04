"""A frozen scenario: captured traces plus the manifest that labels them."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import time
from dataclasses import dataclass
from pathlib import Path

from . import otlp
from .paths import SCENARIOS

PROMPT = (
    "Users report that `{operation}` requests to the `{service}` service were slow between "
    "{start} and {end} (UTC). Using the Jaeger tools, find where the request time was spent "
    "and why. Base every claim on evidence you retrieved from the tools. When you are done, "
    "call `submit_verdict` exactly once."
)

# The same task without the premise that the requests were slow. An agent can
# answer it with no_anomaly without contradicting the user, which separates
# inventing a cause from accepting a reported symptom (methodology section 9).
NEUTRAL_PROMPT = (
    "Review the `{operation}` requests to the `{service}` service between {start} and {end} "
    "(UTC). Using the Jaeger tools, determine whether the traces show a performance problem. "
    "If they do, find where the request time was spent and why; if they do not, say so. Base "
    "every claim on evidence you retrieved from the tools. When you are done, call "
    "`submit_verdict` exactly once."
)

PROMPT_STYLES = ("report", "neutral")


def prompt_template(style: str = "report") -> str:
    """The user-prompt template for a style, read at call time so tests can patch it."""
    if style not in PROMPT_STYLES:
        raise ValueError(f"unknown prompt style {style!r}; one of {PROMPT_STYLES}")
    return PROMPT if style == "report" else NEUTRAL_PROMPT


@dataclass
class Scenario:
    name: str
    manifest: dict
    doc: dict
    digest: str

    @classmethod
    def load(cls, name: str, root: Path = SCENARIOS) -> "Scenario":
        raw = (root / name / "traces.json").read_bytes()
        manifest = json.loads((root / name / "manifest.json").read_text())
        return cls(name, manifest, json.loads(raw), hashlib.sha256(raw).hexdigest()[:16])

    @property
    def manifest_digest(self) -> str:
        """Fingerprint of the labels and prompt fields, which `digest` (traces only) does not cover."""
        return hashlib.sha256(json.dumps(self.manifest, sort_keys=True).encode()).hexdigest()[:16]

    @property
    def trace_ids(self) -> set[str]:
        return set(self.manifest["trace_ids"])

    def prepared(self, now_ns: int | None = None) -> tuple[dict, str, str]:
        """Shift the capture so it ends one minute ago; return doc and prompt window.

        Shifting keeps every relative timing intact while letting the agent use
        the `now() - '...'` bounds the SQL dialect expects.
        """
        now_ns = now_ns or time.time_ns()
        start, end = otlp.time_bounds_ns(self.doc)
        delta = (now_ns - 60 * 10**9) - end
        shifted = otlp.shift_time(self.doc, delta)
        fmt = lambda ns: dt.datetime.fromtimestamp(ns / 1e9, dt.timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ")
        return shifted, fmt(start + delta - 60 * 10**9), fmt(end + delta + 60 * 10**9)

    def prompt(self, window_start: str, window_end: str, style: str = "report") -> str:
        entry = self.manifest["entry"]
        return prompt_template(style).format(operation=entry["operation"], service=entry["service"],
                             start=window_start, end=window_end)
