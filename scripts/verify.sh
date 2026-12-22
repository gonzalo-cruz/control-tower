#!/usr/bin/env bash
# Canonical verification gate: deterministic checks only.
#
# Run from the repo root (`make verify`) or with the repo root as cwd (the
# Kanvas dispatcher runs the trusted copy from the base branch before review).
# The reviewer never has to re-check syntax, style, banned APIs, typing,
# domain purity or broken builds; those must fail here first.
set -euo pipefail

# Always run from the active git repo/worktree root so the gate covers the
# whole tree both when invoked from a subdirectory (e.g. `bash ../../scripts/verify.sh`)
# and when copied to a temp script in /tmp by kanvas-dispatch.py.
REPO_ROOT="$(git rev-parse --show-toplevel 2>/dev/null || (cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd))"
cd "${REPO_ROOT}"

echo "== verify: ruff check =="
uv run ruff check .

echo "== verify: ruff format =="
uv run ruff format --check .

echo "== verify: mypy =="
uv run mypy .

echo "== verify: eval gate (proven-red) =="
uv run pytest -q tests/evals/test_gate_proven_red.py

echo "== verify: tests (e2e-first) =="
uv run pytest -q

if [ -f web/package.json ] && [ -d web/tests ]; then
  echo "== verify: web SSE-sync contract tests, replay bundle parity & typecheck =="
  if [ ! -d web/node_modules ]; then
    (cd web && npm ci --prefer-offline --no-audit --no-fund)
  fi
  (cd web && npm run check:replays && node --test tests/*.test.mjs && npm run typecheck)
fi
