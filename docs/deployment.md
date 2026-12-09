# Deployment

Vigil ships as one container and one optional Postgres service. The default
profile is deliberately boring: SQLite + an in-process vector index. Switch two
environment variables and it runs on Postgres + pgvector.

**Live demo:** <https://dipanshuambilkar03--vigil-web.us-east.modal.run/app/>
(Modal, scale-to-zero, volume-backed SQLite + policy index, deterministic
offline responder).

> Status: both profiles are exercised in CI. The `test` job runs the offline
> SQLite + memory pipeline; the `compose` job boots Postgres + pgvector, waits
> for `/ready`, ingests 25 clauses, posts an observation, and asserts four
> grounded reports plus persisted rows. The `release` job builds the vision
> image, imports Ultralytics/torch, and runs the same API checks in the
> container before publishing to GHCR. This development machine has no Docker
> daemon, so those container paths run on GitHub Actions rather than locally.
> The public Modal deployment is verified separately: health, readiness, the
> console, a 7-detection image analysis, review submission, and persistence
> across a forced container stop.

## Environment

All settings use the `VIGIL_` prefix and can live in `.env`.

| Variable | Default | Notes |
|---|---|---|
| `VIGIL_ENV` | `dev` | `prod` in deployments |
| `VIGIL_DATABASE_URL` | `sqlite:///./vigil.db` | Use `postgresql+psycopg://...` for production |
| `VIGIL_VECTOR_BACKEND` | `memory` | `pgvector` in production |
| `VIGIL_MEMORY_STORE_PATH` | `data/vector_store.json` | Only for the memory backend |
| `VIGIL_LLM_BACKEND` | `fake` | `openai` or `anthropic` |
| `VIGIL_OPENAI_API_KEY` / `VIGIL_ANTHROPIC_API_KEY` | unset | Required for real providers |
| `VIGIL_EMBEDDING_BACKEND` | `hash` | `openai` in production |
| `VIGIL_EMBEDDING_DIM` | `384` | Must match the model (`1536` for `text-embedding-3-small`) |
| `VIGIL_ADMIN_PASSWORD` | unset | Enables password sign-in for the console; protects policy ingestion, saved analyses, and reviews |
| `VIGIL_SESSION_SECRET` | derived | Signs the HttpOnly session cookie; set an explicit random value in deployments |
| `VIGIL_AUTH_SESSION_HOURS` | `8` | Session lifetime before the console asks for the password again |
| `VIGIL_API_KEY` | unset | Optional automation token with the same privileges as the password |
| `VIGIL_LOGIN_RATE_LIMIT` | `10` | Sign-in attempts allowed per client per window |
| `VIGIL_LOGIN_RATE_WINDOW_SECONDS` | `900` | Sign-in rate-limit window length |
| `VIGIL_CORS_ORIGINS` | `*` | Comma-separated or JSON list; wildcard collapses to same-origin in production |
| `VIGIL_MAX_UPLOAD_MB` | `15` | Applies to images and policy files |
| `VIGIL_ANALYZE_RATE_LIMIT` | `60` | Public image previews allowed per client per window |
| `VIGIL_ANALYZE_RATE_WINDOW_SECONDS` | `300` | Rate-limit window length |
| `VIGIL_SKIP_INGEST` | `0` | The image seeds `data/policies` on boot; set `1` to manage it yourself |
| `VIGIL_YOLO_MODEL` | `yolo11n.pt` | Point at the fine-tuned weights |
| `VIGIL_YOLO_LABEL_MAP` | unset | `models/label_map.json` for the fine-tune |

Secrets belong in the platform's secret store (Fly secrets, Render env vars,
GitHub Actions secrets), never in the image.

## Option A — local, production-shaped

```bash
uv sync --extra vision
uv run vigil ingest data/policies --replace

export VIGIL_ENV=prod
export VIGIL_ADMIN_PASSWORD="$(openssl rand -base64 24)"
export VIGIL_SESSION_SECRET="$(openssl rand -hex 32)"
export VIGIL_YOLO_MODEL=models/vigil-ppe-yolo11s.pt
export VIGIL_YOLO_LABEL_MAP=models/label_map.json

uv run uvicorn vigil.api.main:app --host 0.0.0.0 --port 8000
```

Checks:

```bash
curl -s localhost:8000/health | jq
curl -s localhost:8000/ready | jq

# Sign in once and keep the cookie in a jar for admin calls.
curl -s -c cookies.txt -X POST localhost:8000/auth/login \
  -H 'content-type: application/json' \
  -d "{\"password\":\"$VIGIL_ADMIN_PASSWORD\"}" | jq
curl -s -b cookies.txt -X POST localhost:8000/analyze \
  -H 'content-type: application/json' \
  --data @data/samples/north-03-hazard.json | jq '.[0].severity'
```

`VIGIL_API_KEY` remains available as an automation token for CI and scripts:
send it as `Authorization: Bearer <key>` instead of the session cookie. Interactive
users do not need it.

SQLite is single-writer. Keep **one** uvicorn worker on SQLite. With Postgres,
`--workers 2` is fine; each worker opens its own pool connection and its own
pgvector connection.

When `VIGIL_ADMIN_PASSWORD` is set, the console offers **Admin sign in** in the
sidebar. Visitors can still browse incidents, search the policy library, and run
non-persisting photo previews. Signing in unlocks policy ingestion, saving
analyses, and review decisions. The password is exchanged for a signed HttpOnly
cookie, so page scripts never see the credential; the session lasts eight hours
by default.

## Option B — Docker Compose (Postgres + pgvector)

```bash
cp .env.example .env
# edit .env: VIGIL_ADMIN_PASSWORD, VIGIL_SESSION_SECRET, VIGIL_CORS_ORIGINS, and the YOLO paths

docker compose up -d --build
docker compose ps
curl -s localhost:8000/ready | jq
```

What the stack does:

- `db`: `pgvector/pgvector:pg16`, data in the `pgdata` volume, published on
  `127.0.0.1:5433` only.
- `api`: builds the image with the vision extra, mounts `./models` read-only,
  seeds `data/policies` on start, then serves on `:8000`. Set
  `VIGIL_SKIP_INGEST=1` to manage the corpus yourself.
- Both have health checks and `restart: unless-stopped`; the API waits for the
  database.

To use the fine-tuned detector, set in `.env`:

```dotenv
VIGIL_YOLO_MODEL=models/vigil-ppe-yolo11s.pt
VIGIL_YOLO_LABEL_MAP=models/label_map.json
```

Weights are gitignored. The Docker image downloads the release artifacts into
`/app/models` and verifies their SHA-256 at build time, so a managed platform
needs no model volume. Compose still mounts `./models` read-only so a locally
retrained checkpoint can override the baked weights; download the release
artifacts into `models/` first, or remove that mount.

Slim reasoning-only image:

```bash
docker build --build-arg VIGIL_VISION=0 -t vigil:slim .
```

## Option C — managed platform

Any platform that runs a Dockerfile works (Render, Railway, Fly.io, ECS):

- Port **8000**, health check **`/ready`**.
- At least **1 GB** RAM for the vision image (torch + YOLO11s); 2 GB is
  comfortable.
- The image is self-contained: it downloads the release weights and label map
  into `/app/models` and checks their SHA-256 during the build. No model volume
  is required.
- Mount a volume for SQLite, or use managed Postgres with the `vector`
  extension. `PgVectorStore` creates the extension and table on first connect.
- Set `VIGIL_ADMIN_PASSWORD`, `VIGIL_SESSION_SECRET`, and `VIGIL_CORS_ORIGINS`; terminate TLS at the platform.
- The image seeds `data/policies` on boot. Set `VIGIL_SKIP_INGEST=1` if the
  corpus lives outside the image.

Fly.io example:

```bash
fly launch --no-deploy --dockerfile Dockerfile
fly secrets set VIGIL_ADMIN_PASSWORD=... VIGIL_SESSION_SECRET=... \
  VIGIL_LLM_BACKEND=openai VIGIL_OPENAI_API_KEY=...
fly deploy
```

## Option D — Modal (live free deployment)

The public demo runs on Modal's Starter plan, which includes monthly free
compute and does not require a card. The app scales to zero when idle and wakes
on the next request; a Modal Volume keeps the SQLite database and policy index
between containers.

`deploy/modal/vigil_modal.py` builds a CPU image, downloads the release weights
and label map, verifies their SHA-256, installs `deploy/modal/requirements.txt`,
and serves the FastAPI app through `modal.asgi_app()`. It runs with 2 CPU and
2 GB RAM, `max_containers=1` (SQLite is single-writer), and
`scaledown_window=120`.

```bash
# One-time auth. Create a token at https://modal.com/settings/tokens.
uv run --with 'modal>=1.0' modal token set \
  --token-id "$MODAL_TOKEN_ID" --token-secret "$MODAL_TOKEN_SECRET"

# Admin password and cookie signer, injected at runtime and never baked
# into the image. Keep VIGIL_API_KEY only if CI or scripts need a token.
uv run --with 'modal>=1.0' modal secret create vigil-admin \
  VIGIL_ADMIN_PASSWORD="$(openssl rand -base64 24)" \
  VIGIL_SESSION_SECRET="$(openssl rand -hex 32)" \
  VIGIL_API_KEY="$(openssl rand -hex 32)"

uv run --with 'modal>=1.0' modal deploy deploy/modal/vigil_modal.py
```

The `vigil-admin` Secret becomes `VIGIL_ADMIN_PASSWORD`, `VIGIL_SESSION_SECRET`,
and `VIGIL_API_KEY` inside the container. Store the password in a password
manager; it is the credential that adds policies, saves analyses, and records
reviews. Rotate it by updating the Secret and redeploying. Rotating either the
password or the session secret invalidates existing console sessions.

The deploy prints the public URL. Verify it:

```bash
BASE=https://<workspace>--vigil-web.<region>.modal.run
curl -s "$BASE/health" | jq '{status,version,chunks,vision,auth_required}'
curl -s "$BASE/ready" | jq
curl -s -o /dev/null -w '%{http_code}\n' "$BASE/app/"

# Public preview: the report is returned but not persisted.
curl -s -X POST "$BASE/analyze/image" \
  -F 'file=@data/samples/site-two-workers.jpg' | jq \
  '{saved, detections: (.detections|length), reports: (.reports|length)}'

# Admin write: sign in with the password, then reuse the cookie.
curl -s -c cookies.txt -X POST "$BASE/auth/login" \
  -H 'content-type: application/json' \
  -d "{\"password\":\"$VIGIL_ADMIN_PASSWORD\"}" | jq
curl -s -b cookies.txt -X POST "$BASE/analyze/image" \
  -F 'file=@data/samples/site-two-workers.jpg' | jq '{saved}'
```

Expected on the bundled sample: 7 detections and 3 grounded reports. The
container writes to `/data/vigil.db` and `/data/vector_store.json` on the
`vigil-data` volume. To prove persistence, stop the container
(`modal container stop <id> -y`), request `/reports` again, and compare the
review history.

Notes:

- `VIGIL_ADMIN_PASSWORD` and `VIGIL_SESSION_SECRET` come from the `vigil-admin`
  Secret. Visitors keep read-only browsing and preview-only detection; without
  a signed-in session or bearer token, `/ingest`, `/analyze`, `/analyze/events`,
  and `/reports/{id}/review` return 401.
- The public `/health` response is redacted. Backend names and storage paths
  require administrator access.
- In production `/docs`, `/redoc`, and `/openapi.json` are disabled, wildcard
  CORS collapses to same-origin, and image previews are rate-limited in-process.
  There is no LLM key on the live demo, so report prose is deterministic;
  detection, retrieval, grounding verification, severity rules, and review are
  unchanged.
- The Volume stores only the audit trail and policy index. Uploaded photos are
  processed in memory and are not written to disk or to the volume.
- To update the app, run `modal deploy` again. The volume and its data are kept.
- To move to Postgres + pgvector, set the same variables used by Compose and
  remove the SQLite volume mount; `vigil_modal.py` is a starting point, not a
  requirement.

## Publishing the image

`.github/workflows/release.yml` builds and pushes to GHCR when a `v*` tag is
pushed:

```bash
git tag v1.6.0
git push origin v1.6.0
# -> ghcr.io/<owner>/vigil:v1.6.0 and :latest
```

Then:

```bash
docker run -d --name vigil -p 8000:8000 \
  -v "$PWD/models:/app/models:ro" \
  -v vigil-data:/app/data \
  -e VIGIL_ADMIN_PASSWORD=... \
  -e VIGIL_SESSION_SECRET=... \
  ghcr.io/<owner>/vigil:v1.6.0
```

The image seeds `data/policies` on boot and exposes `/ready`; `vigil-data` keeps
SQLite and the memory vector store across restarts. Set `VIGIL_SKIP_INGEST=1` if
the corpus is managed elsewhere.

## Release checklist

Weights are attached once to the release that the Docker image and Modal build
reference (`v1.3.0` in `Dockerfile` and `deploy/modal/vigil_modal.py`). Later
code releases only need notes and, optionally, refreshed metrics:

```bash
git tag -a v1.6.0 -m "v1.6.0 — password sign-in and reliable photo uploads"
git push origin v1.6.0
gh release create v1.6.0 models/vigil_metrics.json \
  --title "v1.6.0 — password sign-in and reliable photo uploads" \
  --notes "Administrator password sign-in with HttpOnly session cookies, native photo pickers, preview-only public analysis."
```

The tag starts the GHCR build. CI runs on `main`; if you publish under a
different owner or name, update the badge in `README.md` and the image path in
the release workflow. If you retrain the detector, update both artifact URLs
and the SHA-256 constants in `Dockerfile` and `deploy/modal/vigil_modal.py`.

## Weights and releases

The repository intentionally does not contain model weights. Attach these to a
GitHub release:

- `vigil-ppe-yolo11s.pt` (19 MB)
- `label_map.json`
- `vigil_metrics.json`

The dataset is CC BY 4.0; keep the attribution from `training/README.md` when
redistributing the weights.

## Operations

- **Health**: `/health` reports backends and capabilities; `/ready` returns 503
  if the database or vector store is unreachable.
- **Logs**: uvicorn access logs plus application exceptions; ship stdout.
- **Backups**: `docker compose exec db pg_dump -U vigil vigil > backup.sql`.
- **Audit**: every event, report and review is stored in SQL; the exact report
  JSON is preserved alongside the typed columns.
- **Upgrades**: `docker compose pull && docker compose up -d` for the published
  image, or rebuild. Database schema is created idempotently on startup.
- **Scaling**: one API process per container is enough for a demo. Beyond that,
  put the detector on its own worker and send `POST /analyze/events` from the
  edge — the API already supports that split.

## Security checklist

- [x] `VIGIL_ADMIN_PASSWORD` and `VIGIL_SESSION_SECRET` set as platform secrets
- [x] Admin routes reject anonymous callers; public image analysis does not persist
- [x] Session cookie is signed, HttpOnly, SameSite=Lax, and Secure in production
- [x] Cross-site cookie writes rejected; bearer automation stays explicit
- [x] Sign-in rate-limited per client
- [x] `/health` redacts backend and storage detail unless the caller is an administrator
- [x] `/docs`, `/redoc`, and `/openapi.json` disabled in production
- [x] Wildcard CORS collapsed to same-origin in production
- [x] Security headers and a restrictive CSP applied by the app
- [x] `/analyze/image` rate-limited in-process per client
- [ ] `VIGIL_CORS_ORIGINS` restricted to the real frontend origin when using a separate frontend
- [ ] TLS terminated in front of the app
- [ ] Postgres not published publicly (compose binds to `127.0.0.1`)
- [ ] Upload limit kept at 15 MB or lower
- [ ] No `.env`, keys, or weights committed
- [ ] Container runs as a non-root user (uid 10001)
- [ ] Human review enabled for `needs_human_review` reports

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| `/ready` 503 | Postgres not up yet, or wrong `VIGIL_DATABASE_URL` |
| `/analyze/image` 501 | image built with `VIGIL_VISION=0` |
| `/analyze/image` 500, "could not read image" | corrupt/unsupported upload |
| `/ingest` or `/analyze` 401 | Sign in at **Admin sign in**, or send `Authorization: Bearer <token>` for automation |
| **Admin sign in** says password sign-in is not configured | Set `VIGIL_ADMIN_PASSWORD`; only the automation token is configured |
| Sign-in succeeds but the next request is anonymous | In production the cookie requires HTTPS; check the deployment URL and proxy headers |
| 429 on **Admin sign in** | Too many attempts from this client; wait for the rate-limit window |
| `/analyze/image` 429 | public preview rate limit reached for this client |
| Empty `reports` on a photo | COCO `yolo11n.pt` is still configured (it has no PPE classes) |
| `pgvector` extension missing | use the `pgvector/pgvector` image, not plain `postgres` |
