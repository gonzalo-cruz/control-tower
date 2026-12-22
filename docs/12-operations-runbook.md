# 12 — Operations Runbook & Hardening Checklist (v2.1 / D26)

Operational procedures for running, securing, backing up, rolling back, and verifying the **Iberian Supply Chain Disruption Control Tower** (`Iberia Polymers` synthetic reference package). Complements [`docs/11-deployment.md`](11-deployment.md).

> **0% proprietary data — 100% synthetic entities + public APIs.**
> MLflow 3 is strictly internal and **never** exposed publicly; the public `/evals` surface reads the sanitized static export [`web/public/evals.json`](../web/public/evals.json).

---

## 1. Security Hardening Surface (Headers, CORS, Rate Limiting, Auth)

| Control | Layer | Exact Configuration / Guarantee | Verified By |
|---|---|---|---|
| **Baseline HTTP headers (API)** | `SecurityHeadersMiddleware` (`src/control_tower/api/security.py`) | `X-Content-Type-Options: nosniff`, `Referrer-Policy: strict-origin-when-cross-origin`, `X-Frame-Options: DENY`, `Permissions-Policy: camera=(), microphone=(), geolocation=()`, `Cross-Origin-Resource-Policy: cross-origin` (explicitly allows Vercel → API CORS reads; applied to `200`, `OPTIONS`, and `429`) | `tests/unit/test_security_audit.py` |
| **Baseline HTTP headers (Web)** | `web/vercel.json` | `X-Content-Type-Options: nosniff`, `Referrer-Policy: strict-origin-when-cross-origin`, `X-Frame-Options: DENY`, `Permissions-Policy: camera=(), microphone=(), geolocation=()` | `tests/unit/test_deploy_config.py` |
| **Strict CORS** | `CORSMiddleware` + `Settings.cors_allowed_origins` | Explicit `http(s)://host[:port]` list only. Wildcards (`*`), paths, queries, and embedded credentials are rejected at boot. `allow_credentials=False`. Methods: `GET`, `POST`, `OPTIONS`. Headers: `Accept`, `Content-Type`, `X-Admin-Key`. | `tests/unit/test_security_audit.py` |
| **Rate limiting** | `RateLimitMiddleware` (`SlidingWindowRateLimiter`) | Thread-safe per-client sliding window (`RATE_LIMIT_REQUESTS_PER_MINUTE`, default `120`; Fly/Render `240`). Returns HTTP `429` + `Retry-After` + `X-RateLimit-*`. `OPTIONS` preflights are exempt; `X-Forwarded-For` is ignored to prevent spoofed bypass. | `tests/unit/test_security_audit.py` |
| **Live-mode auth** | `require_admin_key` | `APP_MODE=replay` (default) requires no key and executes €0.00 LLM calls. `APP_MODE=live` refuses to boot without a non-placeholder `ADMIN_API_KEY` (≥ 16 chars) and strong DB password; every non-`/health` route uses constant-time `hmac.compare_digest` (missing = `401`, wrong = `403`). | `tests/unit/test_security_audit.py` |
| **Public evals isolation** | `src/control_tower/evals/export_static.py` | Static export `web/public/evals.json` contains zero MLflow tracking URIs, zero local filesystem paths, and zero secrets. | `tests/unit/test_evals_static_export.py` |
| **Secret scanning** | `tests/unit/test_security_audit.py` | Scans all tracked files for private keys, API tokens, forbidden `.env`/`.pem`/`.key` files, and asserts `.env.example` contains empty names only. | `make verify` |

---

## 2. LLM Kill Switch & Cost Guards (D24)

Enforced centrally in `src/control_tower/graph/llm.py`:

| Env Var | Default | Safe Emergency Action |
|---|---:|---|
| `LLM_DISABLED` | `false` | Set `true` to hard-kill all outbound LLM calls immediately; graph nodes emit explicit MLflow-traced deterministic fallbacks (`fallback_reason="llm_disabled"`). |
| `APP_MODE` | `replay` | Switch back to `replay` for zero-cost public operation (`€0.00` LLM spend). |
| `DECISION_ENGINE` | `deterministic` | Set `deterministic` to disable both `Jev` and `DeepSeek` remote gates instantly. |
| `LLM_MAX_CALLS_PER_RUN` | `6` | Hard cap on live calls per incident run. |
| `LLM_MAX_COST_PER_RUN_EUR` | `0.05` | Hard per-run spend ceiling before deterministic fallback fires. |
| `LLM_DAILY_BUDGET_EUR` | `1.00` | In-process UTC daily budget ceiling across all runs. |
| `LLM_CACHE_ENABLED` | `true` | Content-addressed cache keyed by `(role, prompt_version, model, input_hash)` (`€0.00` on hits). |

**Emergency kill-switch procedure (Fly.io):**

```bash
fly secrets set --app iberian-control-tower-api \
  LLM_DISABLED=true \
  DECISION_ENGINE=deterministic \
  APP_MODE=replay
fly status --app iberian-control-tower-api
curl -sf https://iberian-control-tower-api.fly.dev/health
```

**Render fallback:** update `LLM_DISABLED=true` and `APP_MODE=replay` in the service Environment tab and click **Manual Deploy → Restart service**.

---

## 3. Rollback Procedures

### 3.1 API (Fly.io)

```bash
# List recent immutable releases and image digests
fly releases --app iberian-control-tower-api

# Roll back immediately to the last known-good image (replace vNN)
fly releases --app iberian-control-tower-api --image
fly deploy --app iberian-control-tower-api --image registry.fly.io/iberian-control-tower-api:<previous-tag>

# Verify Replay health, CORS, and security headers
uv run python scripts/public_smoke.py \
  --api-url https://iberian-control-tower-api.fly.dev \
  --max-fork-ms 1500
```

### 3.2 Frontend (Vercel)

1. Open **Vercel Dashboard → `control-tower-web` → Deployments**.
2. Select the last green deployment → **⋯ → Instant Rollback**.
3. If `NEXT_PUBLIC_API_URL` changed, remember it is inlined at build time — redeploy after fixing the env var.

### 3.3 Render Fallback

In Render Dashboard → **Events**, click **Rollback** on the previous green deploy.

### 3.4 Delta Lakehouse Data Rollback

Delta tables carry immutable `_delta_log` versions (`v0`, `v1`, `v2`). Inspect or restore without regenerating from scratch:

```bash
make health
uv run python -c "from control_tower.lakehouse.delta_io import read_delta_version; print(read_delta_version('data/delta/silver/inventory', 1).num_rows)"
```

Never manually delete individual Parquet files inside `data/delta/`; let `deltalake` commits or full `EXTERNAL_FEEDS_MODE=snapshot make pipeline` rebuilds manage versions.

---

## 4. PostgreSQL Backup & Restore (`pgvector`, `erp.*`, `rag.*`, Checkpoints)

### 4.1 Backup (Local Docker or Fly Proxy)

```bash
# Local Compose
docker compose exec -T postgres \
  pg_dump -U "${POSTGRES_USER:-control_tower}" -d "${POSTGRES_DB:-control_tower}" -Fc \
  > "backup_control_tower_$(date -u +%Y%m%dT%H%M%SZ).dump"

# Fly.io private Postgres (via ephemeral wireguard proxy in another terminal)
fly proxy 15432:5432 --app iberian-control-tower-pg
pg_dump -h 127.0.0.1 -p 15432 -U control_tower -d control_tower -Fc \
  -f "backup_control_tower_prod_$(date -u +%Y%m%dT%H%M%SZ).dump"
```

Store `.dump` files **outside** the repository (encrypted object storage / backup vault) — never commit database dumps.

### 4.2 Restore & Post-Restore Verification

```bash
# Restore cleanly into a fresh pgvector/pgvector:pg16 database
pg_restore --clean --if-exists --no-owner --no-privileges \
  -h 127.0.0.1 -p 15432 -U control_tower -d control_tower \
  backup_control_tower_<timestamp>.dump

# Verify schemas, pgvector extension, and idempotent bootstrap state
psql -h 127.0.0.1 -p 15432 -U control_tower -d control_tower -c "\dx vector"
psql -h 127.0.0.1 -p 15432 -U control_tower -d control_tower -c \
  "SELECT table_schema, count(*) FROM information_schema.tables WHERE table_schema IN ('erp','rag','public') GROUP BY 1 ORDER BY 1;"

# Re-run idempotent bootstrap (safe no-op if tables are already populated)
DATABASE_URL="postgresql://control_tower:<pw>@127.0.0.1:15432/control_tower" \
  uv run python -m control_tower.db.bootstrap
```

If an incident leaves `erp.*` completely unseeded (synthetic demo DB), recover cleanly with `DATABASE_URL=... uv run python -m control_tower.db.bootstrap` (migrations + deterministic `seed=202701`). Note that `erp.execution_ledger` is append-only; backup before wiping anything if audit history matters.

---

## 5. Secret & Key Rotation

Rotate immediately on suspected exposure or every 90 days for Live deployments. Never print or commit secret values.

| Secret | Generation | Rotation Steps | Downtime? |
|---|---|---|---|
| `ADMIN_API_KEY` | `openssl rand -hex 32` | `fly secrets set --app iberian-control-tower-api ADMIN_API_KEY="$NEW_KEY"` (triggers rolling restart); update operator password manager; confirm old key returns `403` and new key succeeds. | Brief restart (~5–10 s) |
| `LLM_API_KEY` | Provider console | Issue new key → `fly secrets set --app iberian-control-tower-api LLM_API_KEY="$NEW_KEY"` → run one smoke call in Live mode → revoke old key in provider console. | Brief restart (~5–10 s) |
| `TYPESAFE_API_KEY` | Typesafe console | Issue new key → `fly secrets set TYPESAFE_API_KEY="$NEW_KEY"` → verify `/health` shows `effective_decision_engine: "jev"` → revoke old key. | Brief restart (~5–10 s) |
| `POSTGRES_PASSWORD` + `DATABASE_URL` | `openssl rand -hex 24` | 1. `ALTER USER control_tower WITH PASSWORD '<new>';` inside Postgres. 2. Immediately run `fly secrets set --app iberian-control-tower-pg POSTGRES_PASSWORD="$NEW_PW"` and `fly secrets set --app iberian-control-tower-api DATABASE_URL="postgresql://control_tower:${NEW_PW}@iberian-control-tower-pg.flycast:5432/control_tower"`. 3. Confirm `/health` and one live Time-Travel fork (writes `dry_run_diff`). | ~15–30 s window between ALTER and API restart |

---

## 6. Best-Effort SLOs (Honest Expectations)

| Surface / Metric | Local / Isolated CI Target | Public Free / Trial Deploy (Best-Effort) | Notes |
|---|---|---|---|
| **Server-side Time-Travel fork (`OR-Tools`)** | `p95 < 300 ms` (measured `170–297 ms`) | `p95 < 300 ms` compute; `< 1,500 ms` incl. public RTT | Asserted in `tests/integration/test_api_replay.py` and `eval_events_dev.json` |
| **API `/health` response** | `< 100 ms` | `< 1,500 ms` warm (cold start ~10–15 s on trial stop) | `.github/workflows/keepalive.yml` pings every 10 min |
| **Public Replay LLM spend** | `€0.00 / run` | `€0.00 / run` | `APP_MODE=replay` makes 0 LLM calls |
| **Availability** | Single-node Docker Compose | Best-effort (single Fly Machine / Render free tier, **not** multi-AZ HA) | Acceptable for portfolio/demo & Stage 1 shadow; move to HA Postgres + ≥ 2 replicas for Stage 3 production |
| **Eval/Chaos gate (`make verify`)** | Deterministic, 100% pass | Runs in CI on `dev` + `events_dev` + 6/6 Chaos | `golden` is frozen and never run as a tuning gate |

---

## 7. Reproducible Clean-Clone Verification

To verify a clean clone reproduces assets, static `/evals`, and verification gates with zero secrets:

```bash
CLONE_DIR="$(mktemp -d)"
git clone --depth 1 --branch main "$(pwd)" "${CLONE_DIR}/control-tower"  # or the active branch before merge
cd "${CLONE_DIR}/control-tower"
uv sync --frozen
test -f web/public/evals.json
test -d data/external/snapshots
test -f data/replays/s1.jsonl
uv run python -m control_tower.evals.export_static --help >/dev/null
uv run pytest -q tests/unit/test_architecture_boundaries.py tests/unit/test_security_audit.py tests/unit/test_evals_static_export.py tests/unit/test_deploy_config.py
rm -rf "${CLONE_DIR}"
```

*(Verified locally on 2026-12-22; see execution log in PR / Kanvas `V21-04` finish note.)*

To regenerate `web/public/evals.json` after an authorized `dev` / `events_dev` / Chaos re-run:

```bash
uv run python -m control_tower.evals.export_static \
  --evals-dir data/evals \
  --chaos-report data/outputs/chaos_report.json \
  --output web/public/evals.json
```
