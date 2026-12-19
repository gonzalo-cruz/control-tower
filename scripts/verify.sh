#!/usr/bin/env bash
# Canonical verification gate: deterministic checks only.
#
# Run from the repo root (`make verify`) or with the repo root as cwd (the
# Kanvas dispatcher runs the trusted copy from the base branch before review).
# The reviewer never has to re-check syntax, style, banned APIs, typing,
# domain purity or broken builds; those must fail here first.
set -euo pipefail

echo "== verify: ruff check =="
uv run ruff check .

echo "== verify: ruff format =="
uv run ruff format --check .

echo "== verify: mypy =="
uv run mypy .

echo "== verify: tests (e2e-first) =="
uv run pytest -q
