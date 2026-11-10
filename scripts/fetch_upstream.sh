#!/usr/bin/env bash
# Clone Jaeger at the pinned commit into .upstream/ and build the two binaries
# the harness needs: the all-in-one `jaeger` and the `hotrod` demo application.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SHA="$(cat "$ROOT/UPSTREAM_SHA")"
SRC="$ROOT/.upstream/jaeger"
BIN="$ROOT/.upstream/bin"

if [ ! -d "$SRC/.git" ]; then
  git clone --filter=blob:none https://github.com/jaegertracing/jaeger.git "$SRC"
fi
git -C "$SRC" fetch --quiet origin "$SHA"
git -C "$SRC" checkout --quiet --detach "$SHA"

mkdir -p "$BIN"
# go.mod pins a newer toolchain than many hosts have; let Go fetch it.
export GOTOOLCHAIN=auto
(cd "$SRC" && go build -o "$BIN/jaeger" ./cmd/jaeger)
(cd "$SRC" && go build -o "$BIN/hotrod" ./examples/hotrod)
echo "built $(git -C "$SRC" rev-parse HEAD) -> $BIN"
