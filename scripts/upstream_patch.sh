#!/usr/bin/env bash
# Apply patches/*.patch to a clean checkout of the pinned commit and run the
# MCP handler tests, then restore the checkout. Requires scripts/fetch_upstream.sh.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SRC="$ROOT/.upstream/jaeger"
PKG=./cmd/jaeger/internal/extension/jaegerquery/internal/mcptools/internal/handlers/

cleanup() { git -C "$SRC" checkout -q -- . && git -C "$SRC" clean -fdq cmd/; }
trap cleanup EXIT

git -C "$SRC" checkout -q --detach "$(cat "$ROOT/UPSTREAM_SHA")"
cleanup
for p in "$ROOT"/patches/*.patch; do
  git -C "$SRC" apply --check "$p"
  git -C "$SRC" apply "$p"
  echo "applied $(basename "$p")"
done
(cd "$SRC" && GOTOOLCHAIN=auto go test "$PKG" -run 'TestSkillFixtures' -count=1 -v | grep -E '^(--- |ok|FAIL)')
(cd "$SRC" && GOTOOLCHAIN=auto go test "$PKG" -count=1)
