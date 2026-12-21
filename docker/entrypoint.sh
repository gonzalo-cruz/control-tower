#!/bin/sh
# Container entrypoint for Render/Fly/local Docker Compose.
# Bootstraps PostgreSQL idempotently (fast no-op when already seeded) and
# starts a single-worker Uvicorn process (Replay sessions are in memory).
set -eu

if [ "${CONTROL_TOWER_DB_BOOTSTRAP:-1}" = "1" ]; then
  if ! python -m control_tower.db.bootstrap --attempts "${DB_BOOTSTRAP_ATTEMPTS:-10}" --retry-delay "${DB_BOOTSTRAP_RETRY_DELAY:-2}"; then
    echo "warning: PostgreSQL bootstrap failed; Replay baseline can still stream, but Time-Travel forks need a reachable database" >&2
  fi
fi

exec uvicorn control_tower.api.main:app \
  --host 0.0.0.0 \
  --port "${PORT:-8000}" \
  --workers 1 \
  --no-access-log
