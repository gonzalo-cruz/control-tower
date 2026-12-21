# 11 — Public Deployment Runbook (F6-01 / D9)

Production topology for the zero-key public demo:

```text
Vercel (Next.js 15 in web/)  ──HTTPS/CORS──►  Fly.io or Render (FastAPI, Docker)
                                                  │
                                                  ├── APP_MODE=replay (default, 0 LLM calls)
                                                  ├── recorded SSE traces (data/replays/*.jsonl)
                                                  ├── live OR-Tools Time-Travel / Unlock forks
                                                  └── PostgreSQL 16 (seeded erp.* baseline)
```

- **Frontend:** `web/` on **Vercel** (Root Directory = `web`, `web/vercel.json`).
- **Backend:** `Dockerfile.api` on **Fly.io** (preferred: always-on machine, no cold start) or
  **Render** (`render.yaml` Blueprint fallback). Both run `APP_MODE=replay` by default.
- **Database:** PostgreSQL 16. The container bootstrap (`python -m control_tower.db.bootstrap`)
  applies migrations and seeds the deterministic `erp.*` baseline only when empty; Time-Travel
  forks still need a reachable database for `dry_run_diff`.
- **Cold start:** The image bakes contract PDFs + Delta/DuckDB assets at build time
  (`python -m control_tower.deploy_assets`), Replay API import skips MLflow/LangChain tracing,
  Fly keeps `min_machines_running = 1` / `auto_stop_machines = "off"`, and
  `.github/workflows/keepalive.yml` pings the public endpoints every 10 minutes.

## 1. Deploy the backend (Fly.io, recommended)

Fly's unmanaged `fly postgres create` image lacks the `vector` extension required by the
PostgreSQL migrations, so this repo deploys a small private `pgvector/pgvector:pg16` app
(`fly.postgres.toml` + `Dockerfile.postgres`) on the same organisation network. No public IP
is allocated; only the FastAPI app reaches it through `*.internal`.

```bash
# 1. Create the API app, the private pgvector Postgres app and its volume.
fly apps create iberian-control-tower-api
fly apps create iberian-control-tower-pg
fly volumes create pg_data --region fra --size 1 --app iberian-control-tower-pg
fly ips allocate-v6 --private --app iberian-control-tower-pg

# 2. Generate the Postgres password once and store it only in Fly secrets.
PGPASS="$(openssl rand -hex 24)"
fly secrets set --app iberian-control-tower-pg POSTGRES_PASSWORD="$PGPASS"
fly deploy --app iberian-control-tower-pg --config fly.postgres.toml --local-only

# 3. Point the API at the private database and set CORS for the Vercel URL.
#    Use the persistent *.flycast hostname so the DB Machine auto-starts when
#    Fly's $1 trial suspends it after 5 minutes (without a card on file).
fly secrets set --app iberian-control-tower-api \
  DATABASE_URL="postgresql://control_tower:${PGPASS}@iberian-control-tower-pg.flycast:5432/control_tower"
fly secrets set --app iberian-control-tower-api \
  CORS_ALLOWED_ORIGINS="https://<your-app>.vercel.app"

# 4. Build and deploy (release_command runs bootstrap/migrations/seed).
#    Use --ha=false on Fly trial accounts (3-machine limit: API + PG).
fly deploy --app iberian-control-tower-api --local-only --ha=false
```

`fly.toml` uses `primary_region = "fra"` (Fly does not currently offer `mad`). Verify
`https://iberian-control-tower-api.fly.dev/health` returns `app_mode: "replay"` and
`live_admin_key_required: false`.

### Deployed reference (F6-01)

- Web (Vercel, Root Directory `web`, connected to GitHub `gonzalo-cruz/control-tower`):
  <https://control-tower-web-six.vercel.app>
- API (Fly.io, `fra`, `APP_MODE=replay`): <https://iberian-control-tower-api.fly.dev>
- PostgreSQL 16 + pgvector (Fly private app `iberian-control-tower-pg`): volume `pg_data` in `fra`.
  The DATABASE_URL uses the private Flycast hostname (`iberian-control-tower-pg.flycast`) so
  Fly auto-starts the database Machine on demand. Note: Fly's $1 Welcome Credit trial without a
  card stops every Machine 5 minutes after start regardless of `auto_stop_machines`; `.flycast`
  makes the DB wake transparently (API cold start after idle is ~10–15 s until a card/plan
  removes the trial stop).

### Render Blueprint fallback

1. Render Dashboard → **New → Blueprint** → select the repository (`render.yaml`).
2. If Render rejects the free Postgres plan on your account, provision Neon/Fly Postgres and
   set `DATABASE_URL` as a secret on the web service instead.
3. Set `CORS_ALLOWED_ORIGINS` to the Vercel URL (explicit origin, no wildcard).
4. The Docker entrypoint runs the idempotent bootstrap before Uvicorn starts. Render free
   instances spin down after 15 minutes of inactivity; set repository Actions variables
   `PUBLIC_API_URL` and `PUBLIC_WEB_URL` so `.github/workflows/keepalive.yml` keeps it warm.

## 2. Deploy the frontend (Vercel)

Vercel → **Add New Project** → import the repository:

| Setting | Value |
| --- | --- |
| Root Directory | `web` |
| Framework Preset | Next.js |
| Install Command | `npm ci --no-audit --no-fund` |
| Build Command | `npm run build` |
| Environment Variable | `NEXT_PUBLIC_API_URL=https://iberian-control-tower-api.fly.dev` |

`NEXT_PUBLIC_API_URL` is inlined at build time, so set it **before** the first production
build. `web/vercel.json` adds strict security headers. After Vercel assigns the public URL,
update `CORS_ALLOWED_ORIGINS` on the backend to that exact origin and redeploy/restart.

CLI equivalent:

```bash
cd web
vercel link
vercel env add NEXT_PUBLIC_API_URL production   # enter https://<api-host>
vercel --prod
```

## 3. Live mode behind `X-Admin-Key`

The deployed default is `APP_MODE=replay` (zero LLM keys, public, no admin header).

Live LLM execution requires switching the backend to `APP_MODE=live` with a strong
`ADMIN_API_KEY` (>= 16 chars, no placeholder) plus `LLM_API_KEY` and a secure database
password. In `APP_MODE=live`, every non-`/health` route requires the `X-Admin-Key` header
(missing = 401, wrong = 403); the UI's Live mode drawer sends it.

```bash
fly secrets set \
  APP_MODE=live \
  ADMIN_API_KEY="<strong-random-secret>" \
  LLM_API_KEY="<provider-key>" \
  DECISION_ENGINE=llm
```

To keep the zero-key public Replay URL alive while also having a Live backend, deploy a
second service/app with `APP_MODE=live` and point a separate frontend deployment at it; do not
flip the public Replay app to `live` during outreach unless you intend the admin header to be
required on all routes.

## 4. Public smoke test

Run against the deployed URLs from a machine close to the backend region (or locally against
the production build). The script checks the web page + `/health` budget (`< 1.5 s`), 2.5D
telemetry, S1 baseline Replay, live Valencia Time-Travel (`INFEASIBLE` + IIS), live Clause
11.3 Force Majeure Unlock fork + legal packet, forensic PDF PNG/bbox headers, and lakehouse
health — without API keys.

```bash
uv run python scripts/public_smoke.py \
  --api-url https://iberian-control-tower-api.fly.dev \
  --web-url https://control-tower-web-six.vercel.app \
  --max-page-ms 1500 \
  --max-fork-ms 1500
```

The server-side fork compute SLA (`<300 ms`) is asserted by
`tests/integration/test_api_replay.py` and was measured locally at ~86–122 ms; over the public
internet path add network RTT, so use `--max-fork-ms 1500` for the remote smoke check.

## 5. Local production verification (no cloud account needed)

```bash
# 1. Build deterministic offline assets (contract PDFs + Delta/DuckDB).
uv run python -m control_tower.deploy_assets

# 2. Bootstrap Postgres (migrations + seed if empty).
uv run python -m control_tower.db.bootstrap

# 3. Serve the production API locally.
APP_MODE=replay EXTERNAL_FEEDS_MODE=snapshot DECISION_ENGINE=deterministic \
  uv run uvicorn control_tower.api.main:app --host 127.0.0.1 --port 8000 --workers 1

# 4. In another shell, run the smoke script against it.
uv run python scripts/public_smoke.py --api-url http://127.0.0.1:8000 --max-fork-ms 300
```

Container check:

```bash
docker build -f Dockerfile.api -t control-tower-api:local .
docker run --rm -p 8000:8000 \
  -e DATABASE_URL=postgresql://control_tower:control_tower@host.docker.internal:5432/control_tower \
  -e APP_MODE=replay control-tower-api:local
```

## 6. Checklist after deploy

- [ ] `GET <api>/health` → `app_mode: "replay"`, response `< 1.5 s`.
- [ ] Vercel URL loads the 2.5D theatre with `NEXT_PUBLIC_API_URL` pointing at the API.
- [ ] S1 baseline, Valencia Time-Travel and Force Majeure Unlock work with no `X-Admin-Key`.
- [ ] `CORS_ALLOWED_ORIGINS` equals the Vercel origin (no wildcard).
- [ ] Set Actions variables `PUBLIC_API_URL` / `PUBLIC_WEB_URL` for keepalive.
- [ ] No secrets committed (`.env` stays local; use Fly/Render secret stores).
