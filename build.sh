#!/usr/bin/env bash
# Lint, test, and build the container image. Exits non-zero on the first failure.
set -euo pipefail

cd "$(dirname "$0")"

IMAGE="${IMAGE:-ampari:local}"

run() {
    echo "==> $*"
    "$@"
}

# Prefer running tools through Poetry's environment when available, so the
# script works the same locally and in CI.
if command -v poetry >/dev/null 2>&1; then
    RUN=(poetry run)
else
    RUN=()
fi

echo "=== Lint (ruff) ==="
run "${RUN[@]}" ruff check .
run "${RUN[@]}" ruff format --check .

echo "=== Tests (pytest) ==="
run "${RUN[@]}" pytest

echo "=== Container image build ==="
run docker build -t "$IMAGE" .

echo "=== Build complete: $IMAGE ==="
