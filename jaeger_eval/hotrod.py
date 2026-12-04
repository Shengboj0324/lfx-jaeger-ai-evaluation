"""HotROD driver used only when (re)capturing scenarios."""

from __future__ import annotations

import concurrent.futures
import os
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

from .paths import HOTROD_BIN

FRONTEND = "http://localhost:8080"
CUSTOMERS = ("123", "392", "731", "567")


class HotRod:
    """Run `hotrod all`, exporting spans over OTLP/HTTP to the local Jaeger."""

    def __init__(self, disable_db_mutex: bool, route_workers: int | None = None,
                 log_path: Path | None = None, db_delay_ms: int | None = None):
        self.disable_db_mutex = disable_db_mutex
        self.route_workers = route_workers
        self.db_delay_ms = db_delay_ms
        self.log_path = log_path
        self._proc: subprocess.Popen | None = None

    @property
    def args(self) -> list[str]:
        args = [str(HOTROD_BIN), "all"]
        if self.disable_db_mutex:
            args.append("--fix-disable-db-conn-mutex")
        if self.route_workers is not None:
            args.append(f"--fix-route-worker-pool-size={self.route_workers}")
        if self.db_delay_ms is not None:
            args.append(f"--fix-db-query-delay={self.db_delay_ms}ms")
        return args

    def __enter__(self) -> "HotRod":
        log = open(self.log_path or os.devnull, "wb")
        env = {**os.environ, "OTEL_EXPORTER_OTLP_ENDPOINT": "http://localhost:4318"}
        self._proc = subprocess.Popen(self.args, stdout=log, stderr=log, env=env)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                urllib.request.urlopen(f"{FRONTEND}/config", timeout=0.5).read()
                return self
            except (urllib.error.URLError, OSError):
                time.sleep(0.2)
        self.__exit__()
        raise TimeoutError("hotrod did not become ready")

    def __exit__(self, *exc) -> None:
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self._proc.kill()

    @staticmethod
    def burst(rounds: int = 2) -> list[float]:
        """Fire len(CUSTOMERS) * rounds concurrent /dispatch requests.

        Returns client-observed latencies in seconds, in completion order.
        """
        urls = [
            f"{FRONTEND}/dispatch?customer={c}&nonse={r}"
            for r in range(rounds)
            for c in CUSTOMERS
        ]

        def fetch(url: str) -> float:
            start = time.monotonic()
            urllib.request.urlopen(url, timeout=60).read()
            return time.monotonic() - start

        with concurrent.futures.ThreadPoolExecutor(max_workers=len(urls)) as pool:
            return sorted(pool.map(fetch, urls))
