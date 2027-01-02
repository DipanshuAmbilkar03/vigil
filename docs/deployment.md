# Deployment

ClearCite ships as one container and one optional Postgres service. The default
profile is deliberately boring: SQLite + an in-process vector index. Switch two
environment variables and it runs on Postgres + pgvector.

**Live demo:** <https://dipanshuambilkar03--vigil-web.us-east.modal.run/app/>
(Modal, scale-to-zero, volume-backed SQLite + policy index, deterministic
offline responder).

> Status: both profiles are exercised in CI. The `test` job runs the offline
> SQLite + memory pipeline; the `compose` job boots Postgres + pgvector, waits
> for `/ready`, ingests 24 clauses, posts an observation, and asserts four
> grounded reports (one routed to human review) plus persisted rows. The `release` job builds the vision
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
| `VIGIL_DATABASE_SSL_MODE` | unset | Required explicitly for PostgreSQL in `prod` (`require`, `verify-full`, ...); Compose sets `disable` for its private bundled network |
| `VIGIL_DATABASE_SSL_ROOT_CERT` | unset | CA file when using `verify-ca` / `verify-full` |
| `VIGIL_VECTOR_BACKEND` | `memory` | `pgvector` in production |
| `VIGIL_MEMORY_STORE_PATH` | `data/vector_store.json` | Only for the memory backend |
| `VIGIL_LLM_BACKEND` | `fake` | `openai` or `anthropic`; `fake` is the offline demo responder and warns in `prod` |
| `VIGIL_OPENAI_API_KEY` / `VIGIL_ANTHROPIC_API_KEY` | unset | Required for real providers; startup fails loudly if missing |
| `VIGIL_LLM_TIMEOUT_SECONDS` | `60` | Per-request timeout for real provider calls |
| `VIGIL_LLM_MAX_TOKENS` | `6000` | Token budget for structured safety assessments; reasoning-heavy models may need several thousand |
| `VIGIL_CHAT_MAX_TOKENS` | `2500` | Token budget for grounded chat replies, including image questions |
| `VIGIL_OPENAI_BASE_URL` / `VIGIL_ANTHROPIC_BASE_URL` | unset | Optional proxies or OpenAI-compatible gateways (LiteLLM, vLLM, Ollama, Meta Muse at `https://api.meta.ai/v1`) |
| `VIGIL_EMBEDDING_BACKEND` | `hash` | `openai` in production; `hash` warns in `prod` |
| `VIGIL_EMBEDDING_DIM` | `384` | Must match the model (`1536` for `text-embedding-3-small`) |
| `VIGIL_ADMIN_PASSWORD` | unset | Enables password sign-in for the console; protects saved analyses, ingest, reviews, the incident log, and statistics |
| `VIGIL_SESSION_SECRET` | derived | Fingerprints server-side admin sessions so a DB leak does not expose a testable password verifier; set an explicit random value in deployments |
| `VIGIL_AUTH_SESSION_HOURS` | `8` | Absolute session lifetime before the console asks for the password again |
| `VIGIL_AUTH_SESSION_IDLE_MINUTES` | `60` | Server-side idle timeout; `0` disables only the idle cap and keeps the absolute expiry |
| `VIGIL_API_KEY` | unset | Optional automation token with the same privileges as the password |
| `VIGIL_LOGIN_RATE_LIMIT` | `5` | *Failed* sign-ins allowed per IP (and per IP+identity) per window; successful logins never count; counters live in the app DB (`rate_limit_hits`) |
| `VIGIL_LOGIN_RATE_WINDOW_SECONDS` | `900` | Failed sign-in window length |
| `VIGIL_REGISTER_RATE_LIMIT` / `VIGIL_REGISTER_RATE_WINDOW_SECONDS` | `5` / `3600` | Registration attempts per IP per window |
| `VIGIL_SEARCH_RATE_LIMIT` / `VIGIL_SEARCH_RATE_WINDOW_SECONDS` | `120` / `60` | `GET /search` requests per IP per window |
| `VIGIL_INGEST_RATE_LIMIT` / `VIGIL_INGEST_RATE_WINDOW_SECONDS` | `10` / `3600` | `POST /ingest` requests per IP per window |
| `VIGIL_REPORT_QUOTA_PER_USER` | `500` | Saved reports per normal-user account (`0` disables). No email verification exists (no mailer); register throttling + this quota bound throwaway accounts |
| `VIGIL_CORS_ORIGINS` | `*` | Comma-separated or JSON list; wildcard collapses to same-origin in production |
| `VIGIL_MAX_UPLOAD_MB` | `15` | Applies to images and policy files; enforced while reading (413) |
| `VIGIL_MAX_IMAGE_PIXELS` | `25000000` | Reject images above this pixel budget before decode |
| `VIGIL_MIN_IMAGE_SIDE` | `480` | Emit a non-blocking low-resolution warning below this short side |
| `VIGIL_ALLOW_ANONYMOUS_ANALYZE` | `false` | Image analysis requires sign-in; `true` restores anonymous previews (never persisted, bounded by the analyze quota + anonymous upload cap) |
| `VIGIL_ANONYMOUS_MAX_UPLOAD_MB` | `10` | Upload cap for anonymous previews when enabled |
| `VIGIL_ANALYZE_TIMEOUT_SECONDS` | `120` | Per-stage timeout (prepare/detect/assess) for image analysis; 504 on expiry |
| `VIGIL_ANALYZE_RATE_LIMIT` | `10` | Image analyses allowed per user/IP per window |
| `VIGIL_ANALYZE_RATE_LIMIT_ADMIN` | `200` | Image analyses allowed per hour for administrators |
| `VIGIL_ANALYZE_RATE_WINDOW_SECONDS` | `3600` | Rate-limit window length |
| `VIGIL_ALLOW_REGISTRATION` | `true` | Normal accounts can self-register with an email and password (8+ chars, stored only as salted scrypt hashes) into owner-scoped private workspaces; set `false` to close public registration |
| `VIGIL_ALLOW_ANONYMOUS_CHAT` | `false` | Chat requires sign-in in authenticated deployments (401 for visitors); `true` restores anonymous chat under the chat rate limit |
| `VIGIL_CHAT_VISITOR_MODEL` | `true` | With anonymous chat enabled, whether visitors may use the configured model via `POST /chat`; `false` gives visitors the verified local responder and reserves model calls for signed-in accounts |
| `VIGIL_CHAT_RATE_LIMIT` | `30` | Policy-chat messages allowed per client per window |
| `VIGIL_CHAT_RATE_WINDOW_SECONDS` | `300` | Policy-chat rate-limit window length |
| `VIGIL_SKIP_INGEST` | `0` | The image seeds `data/policies` on boot; set `1` to manage it yourself |
| `VIGIL_YOLO_MODEL` | `yolo11n.pt` | Point at the fine-tuned weights |
| `VIGIL_YOLO_LABEL_MAP` | unset | `models/label_map.json` for the fine-tune |

Secrets belong in the platform's secret store (Fly secrets, Render env vars,
GitHub Actions secrets), never in the image. Docker Compose also requires
`VIGIL_POSTGRES_PASSWORD` (shared by the `db` and `api` services; generate with
`openssl rand -hex 24`). `.env` is gitignored and should stay `0600`.

The console's policy chat calls the same-origin `POST /chat` endpoint, where the
server-side LLM client is the only thing that ever sees provider keys; responses
contain no credentials. When a real model is configured, the request includes a
bounded, re-encoded JPEG thumbnail of the active photo so it can answer photo
questions alongside policy questions; the local offline responder uses only the
structured photo snapshot. Every model policy answer is accepted only when its
clause IDs and quotes verify against retrieved policy text, otherwise the local
deterministic answer is returned with a notice; provider failures fall back the
same way. Set `VIGIL_CHAT_VISITOR_MODEL=false` to keep provider-backed chat for signed-in
accounts while visitors still get grounded local answers.

To use a real LLM in production, set `VIGIL_LLM_BACKEND=openai` (or
`anthropic`), the corresponding API key, and `VIGIL_EMBEDDING_BACKEND=openai`
with `VIGIL_EMBEDDING_DIM=1536`, then re-ingest the policy corpus. The same
`VIGIL_OPENAI_BASE_URL` / `VIGIL_ANTHROPIC_BASE_URL` settings point the clients
at an approved gateway or a self-hosted OpenAI-compatible model. If the
provider fails, the API stays up: each affected finding is returned with
`needs_human_review=true`, no citation, and confidence `0` instead of failing
the request. Photo uploads are validated by content, auto-oriented from EXIF,
re-encoded without metadata, and checked against a pixel budget before
inference. The production contract and its acceptance tests live in
`docs/specs/production-readiness.md`.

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

# Optional normal account: its analyses are saved to its own workspace.
curl -s -c user-cookies.txt -X POST localhost:8000/auth/register \
  -H 'content-type: application/json' \
  -d '{"email":"reviewer@example.com","password":"a-long-user-password"}' | jq
```

`VIGIL_API_KEY` remains available as an automation token for CI and scripts:
send it as `Authorization: Bearer <key>` instead of the session cookie. Interactive
users do not need it.

SQLite is single-writer. Keep **one** uvicorn worker on SQLite. With Postgres,
`--workers 2` is fine; each worker opens its own pool connection and its own
pgvector connection.

When `VIGIL_ADMIN_PASSWORD` is set, the console offers **Admin** sign-in in the
account dialog. Normal visitors and users can create an email/password account
(the **Create account** tab) and sign in to their own private workspace;
each normal account reads only its own saved photos, findings, reviews, and
statistics, and foreign report IDs return `404`. The public policy library,
search stays available to visitors; image analysis and chat require
sign-in (set `VIGIL_ALLOW_ANONYMOUS_ANALYZE=true` / `VIGIL_ALLOW_ANONYMOUS_CHAT=true`
to restore anonymous previews/chat). Administrators unlock deployment-wide incident reads, policy
ingestion, saving analyses without an owner, and reviewing any report. Passwords
are stored only as salted scrypt hashes; the password or bearer token is
exchanged for a random opaque session token in an `HttpOnly`, `SameSite=Lax`
cookie (also `Secure` in production). Only the token's SHA-256 hash is stored,
in `admin_sessions` or `user_sessions`, so page scripts never see the credential
and a database leak cannot replay or guess a session. Sessions expire after
eight hours absolute and 60 minutes idle by default, logout or switching
accounts revokes the prior token, and rotating either the administrator
password or session secret invalidates existing admin sessions. With no admin
credential in a non-production `dev` workspace, an open local administrator
workspace is allowed only while zero normal accounts exist; registering the
first account closes anonymous access. Production never opens a shared
workspace.

## Option B — Docker Compose (Postgres + pgvector)

```bash
cp .env.example .env
# edit .env: VIGIL_POSTGRES_PASSWORD, VIGIL_ADMIN_PASSWORD,
# VIGIL_SESSION_SECRET, VIGIL_CORS_ORIGINS, and the YOLO paths
# (e.g. VIGIL_POSTGRES_PASSWORD="$(openssl rand -hex 24)")

docker compose up -d --build
docker compose ps
curl -s localhost:8000/ready | jq
```

What the stack does:

- `db`: `pgvector/pgvector:pg16`, data in the `pgdata` volume, published on
  `127.0.0.1:5433` only. Compose refuses to start without
  `VIGIL_POSTGRES_PASSWORD`; there is no default database password.
- `api`: builds the image with the vision extra, mounts `./models` read-only,
  seeds `data/policies` on start, then serves on `:8000`. Set
  `VIGIL_SKIP_INGEST=1` to manage the corpus yourself. The bundled Compose
  network is private and Postgres there has TLS off, so Compose sets
  `VIGIL_DATABASE_SSL_MODE=disable` explicitly; point
  `VIGIL_DATABASE_URL` at a TLS-enabled database (e.g. managed Postgres) with
  `VIGIL_DATABASE_SSL_MODE=verify-full` and `VIGIL_DATABASE_SSL_ROOT_CERT`
  instead.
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
- Set `VIGIL_ADMIN_PASSWORD`, `VIGIL_SESSION_SECRET`, and `VIGIL_CORS_ORIGINS`; terminate TLS at the platform. With PostgreSQL, also set `VIGIL_DATABASE_SSL_MODE` (`verify-full` with `VIGIL_DATABASE_SSL_ROOT_CERT` when the provider supplies a CA); production refuses to boot without an explicit TLS choice.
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

# Admin password and session fingerprint secret, injected at runtime and never
# baked into the image. Keep VIGIL_API_KEY only if CI or scripts need a token.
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
curl -s "$BASE/health" | jq
curl -s "$BASE/ready" | jq
curl -s -o /dev/null -w '%{http_code}\n' "$BASE/app/"

# Anonymous image analysis is refused (401) in authenticated deployments.
curl -s -o /dev/null -w '%{http_code}\n' -X POST "$BASE/analyze/image" \
  -F 'file=@data/samples/site-two-workers.jpg'

# Admin write: sign in with the password, then reuse the cookie.
curl -s -c cookies.txt -X POST "$BASE/auth/login" \
  -H 'content-type: application/json' \
  -d "{\"password\":\"$VIGIL_ADMIN_PASSWORD\"}" | jq
curl -s -b cookies.txt -X POST "$BASE/analyze/image" \
  -F 'file=@data/samples/site-two-workers.jpg' | jq '{saved}'
```

Expected on the bundled sample: 7 detections and 4 grounded reports (one high
helmet finding, one medium face-covering finding and two medium vest findings).
The container writes to `/data/vigil.db` and `/data/vector_store.json` on the
`vigil-data` volume (both tightened to `0600`). To prove persistence, stop the
container (`modal container stop <id> -y`), request `/reports` again with the
signed-in cookie or bearer token, and compare the review history.

Notes:

- `VIGIL_ADMIN_PASSWORD` and `VIGIL_SESSION_SECRET` come from the `vigil-admin`
  Secret. Visitors keep policy browsing/search and local chat; image
  analysis requires a signed-in session (or the anonymous-preview opt-in
  above). Without a signed-in session or bearer token, `/reports`,
  `/reports/{id}`, `/stats`, `/auth/me`, `/ingest`, `/analyze`,
  `/analyze/events`, and `/reports/{id}/review` return 401. Normal accounts can
  self-register and see only their own saved analyses; administrator routes
  reject normal-user sessions with 403, and admin sessions or bearer tokens see
  deployment-wide records. Sessions live in `admin_sessions` or
  `user_sessions`, so they survive a container restart until
  expiry/revocation. Set `VIGIL_ALLOW_REGISTRATION=false` if the deployment
  should not accept public sign-ups.
- `/health` returns exactly `{"status": "ok"}` for every caller; no backend
  names, versions, or storage paths are exposed.
- In production `/docs`, `/redoc`, and `/openapi.json` are disabled, wildcard
  CORS collapses to same-origin, and rate limits are enforced from the
  shared app DB (`rate_limit_hits`), not per-process memory.
  There is no LLM key on the live demo, so report prose is deterministic;
  detection, retrieval, grounding verification, severity rules, and review are
  unchanged.
- The Volume stores only the audit trail, account and session hashes, and
  policy index. Uploaded photos are processed in memory and are not written to
  disk or to the volume. Chat history is browser-ephemeral and is never
  persisted. The volume itself is backed by Modal's storage; enable
  volume/disk encryption and backups appropriate to your data policy.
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

## Data storage and isolation

ClearCite supports **per-user private workspaces** alongside the deployment-wide
administrator view. Normal accounts register with an email and password
(`VIGIL_ALLOW_REGISTRATION=false` closes registration); administrators sign in
with the shared password or present a bearer token.

| Table | Columns (abridged) | Ownership boundary |
|---|---|---|
| `events` | `event_id` PK, `hazard`, `camera_id`, `frame_ref`, `zone`, `captured_at`, `confidence`, `payload` JSON, `owner_id` FK → `users.id` nullable, `created_at` | `owner_id` set for normal-user uploads; `NULL` = administrator/deployment workspace and legacy rows |
| `reports` | `id` PK, `event_id` FK → `events` (unique, cascade delete), `severity`, `grounded`, `needs_human_review`, `confidence`, `latency_ms`, `model`, `citations` JSON, `payload` JSON, `created_at` | Scoped through its event's `owner_id` |
| `reviews` | `id` PK, `event_id` FK → `events` (cascade delete), `decision`, `reviewer`, `note`, `created_at` | Scoped through its event's `owner_id` |
| `users` | `id` PK, `email` (unique), `password_hash` (salted scrypt), `created_at` | One row per normal account |
| `admin_sessions` | `id` PK, `token_hash` (unique SHA-256), `credential_fingerprint`, `created_at`, `last_seen_at`, `expires_at`, `revoked_at` | One row per signed-in administrator session |
| `user_sessions` | `id` PK, `user_id` FK → `users.id` (cascade delete), `token_hash` (unique SHA-256), `created_at`, `last_seen_at`, `expires_at`, `revoked_at` | One row per signed-in normal account session |

What is isolated:

- **Sessions** are per-browser-login rows. Each sign-in creates a random
  256-bit token; only its SHA-256 hash is stored. Sessions have independent
  absolute expiry, 60-minute idle timeout, revocation on logout, and switching
  accounts in one browser revokes the previous cookie's row. Administrator
  sessions also carry a credential fingerprint so changing the admin password
  or session secret kills every existing admin session. The raw token appears
  nowhere in the database. Normal-account passwords are stored only as salted
  scrypt hashes.
- **Per-user records** are isolated. A normal user's `/reports`,
  `/reports/{id}`, review endpoint, and `/stats` are filtered to their
  `owner_id`; foreign or missing IDs return `404` without revealing existence,
  and normal-user reviews are attributed to the account email. Deterministic
  event IDs namespace uploads per owner so identical filenames cannot collide
  or overwrite another account's row. Administrators see every owner's records
  and can review any report. Anonymous callers get `401` for stored data
  whenever auth is configured, in production, or after any normal account has
  been registered. A credential-free local `dev` workspace stays open only
  while zero normal accounts exist; registering the first account closes it.
  Production never opens a shared workspace.
- **Public vs authenticated access**: visitors can browse the shared policy
  library and search and get grounded local chat. `POST /analyze/image`
  requires a signed-in principal (owner-scoped for normal users, `NULL` owner
  for administrators) unless `VIGIL_ALLOW_ANONYMOUS_ANALYZE=true`, in which case
  anonymous previews run under the per-IP quota and are never written. Admin-only routes (`/ingest`, `/analyze`,
  `/analyze/events`, `/auth/me`) return `403` for normal-user sessions. Chat is
  ephemeral: `POST /chat` stores nothing, and the browser clears chat, reports,
  frames, and detail state on sign-out, account switch, or cross-tab auth
  changes. Uploaded photos are processed in memory and never written to disk.
- **Local files**: SQLite (`vigil.db`, plus journal/WAL sidecars) and
  `data/vector_store.json` are `0600`. The vector store writes a temp file and
  atomically replaces the target. SQLite connections enable
  `PRAGMA foreign_keys=ON`, `busy_timeout=5000`, and `PRAGMA secure_delete=ON`.
- **PostgreSQL**: TLS mode is explicit (`VIGIL_DATABASE_SSL_MODE` /
  `VIGIL_DATABASE_SSL_ROOT_CERT`, or `sslmode` in the URL); production refuses
  to start without one. Compose requires `VIGIL_POSTGRES_PASSWORD` and binds
  Postgres to `127.0.0.1` only. The pgvector client uses the same TLS-aware DSN
  as SQLAlchemy.
- **Data at rest**: the app enforces file permissions and transport TLS but does
  not encrypt database pages itself. Use an encrypted volume/managed disk for
  production and encrypt backups.

## Operations

- **Health**: `/health` reports backends and capabilities; `/ready` returns 503
  if the database or vector store is unreachable.
- **Logs**: uvicorn access logs plus application exceptions; ship stdout.
- **Backups**: `docker compose exec db sh -c 'pg_dump -U vigil vigil' > backup.sql`
  (or `sqlite3 /data/vigil.db ".backup '/data/backup.db'"` on SQLite). Store
  backups encrypted and `0600`; test restores. Rotating
  `VIGIL_SESSION_SECRET` after a restore invalidates restored sessions.
- **Retention**: there is no automatic purge. Decide a retention window per
  policy; deleting `events` cascades to `reports` and `reviews` via foreign
  keys, deleting a user cascades their sessions (and should be paired with
  removing their events), and expired/revoked `admin_sessions` and
  `user_sessions` are pruned on subsequent sign-ins.
- **Audit**: every event, report and review is stored in SQL; the exact report
  JSON is preserved alongside the typed columns.
- **Upgrades**: `docker compose pull && docker compose up -d` for the published
  image, or rebuild. Schema is created idempotently on startup
  (`admin_sessions`, `users`, `user_sessions`, and the nullable
  `events.owner_id` column are added to existing SQLite/Postgres databases;
  existing rows remain administrator-workspace rows, and existing SQLite file
  modes are tightened to `0600`).
- **Scaling**: one API process per container is enough for a demo. Beyond that,
  put the detector on its own worker and send `POST /analyze/events` from the
  edge — the API already supports that split. On SQLite keep one API worker;
  PostgreSQL supports multiple workers.

## Security checklist

- [x] `VIGIL_ADMIN_PASSWORD` and `VIGIL_SESSION_SECRET` set as platform secrets
- [x] Admin routes reject anonymous callers and normal-user sessions; stored incident reads and `/stats` require a signed-in principal, scoped to the owner for normal users and deployment-wide for administrators
- [x] Normal-user accounts store only salted scrypt password hashes; registration is rate-limited and blocks cross-origin requests
- [x] Per-user isolation: identical filenames produce owner-namespaced event IDs; cross-user report detail, review, and stats queries are denied with `404`/scoped totals; admins still see all owners
- [x] Production fails closed without credentials; a local credential-free workspace opens only in non-prod with zero normal users and closes after the first registration
- [x] Sessions are opaque server-side rows in `admin_sessions`/`user_sessions`: cookie HttpOnly, SameSite=Lax, Secure in production; only token hashes stored; idle/absolute expiry, logout/switch revocation, and credential-rotation invalidation for admins
- [x] Chat history is browser-ephemeral and `POST /chat` persists nothing; image analysis requires sign-in (anonymous previews only via explicit opt-in, never persisted), and uploads are never written to disk
- [x] SQLite database and vector files are `0600`; foreign keys, `busy_timeout`, and `secure_delete` enabled per connection; vector store replaces atomically
- [x] PostgreSQL production requires explicit TLS (`VIGIL_DATABASE_SSL_MODE` or `sslmode`); Compose requires `VIGIL_POSTGRES_PASSWORD`
- [x] Cross-site cookie writes rejected; bearer automation stays explicit
- [x] Failed sign-ins, registrations, chat, search, ingest, and image analysis rate-limited per client from the shared app DB, with `Retry-After` on 429
- [x] `/health` returns exactly `{"status": "ok"}`
- [x] `/docs`, `/redoc`, and `/openapi.json` disabled in production
- [x] Wildcard CORS collapsed to same-origin in production
- [x] Security headers and a restrictive CSP applied by the app
- [x] `/analyze/image` rate-limited in-process per client
- [x] `/chat` rate-limited in-process per client; no credentials accepted or returned
- [x] Policy-chat model calls proxied server-side with verified citations and local fallback
- [x] Provider API keys never embedded in HTML/JS or exposed in API responses
- [ ] `VIGIL_CORS_ORIGINS` restricted to the real frontend origin when using a separate frontend
- [ ] TLS terminated in front of the app
- [ ] Postgres not published publicly (compose binds to `127.0.0.1`)
- [ ] Upload limit kept at 15 MB or lower
- [ ] No `.env`, keys, or weights committed
- [ ] Container runs as a non-root user (uid 10001)
- [ ] Human review enabled for `needs_human_review` reports
- [ ] Database volume/disk and backups encrypted at rest; restore tested; retention window defined
- [ ] Self-registration reviewed for the deployment (`VIGIL_ALLOW_REGISTRATION=false` if only invited accounts should exist)
- [ ] Named administrator accounts, roles, or SSO; all administrators still share one credential and the deployment-wide view

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| `/ready` 503 | Postgres not up yet, or wrong `VIGIL_DATABASE_URL` |
| Startup error: PostgreSQL requires explicit TLS | Set `VIGIL_DATABASE_SSL_MODE=require`/`verify-full` or add `sslmode` to `VIGIL_DATABASE_URL` (Compose sets `disable` for its private network) |
| Compose exits: `set VIGIL_POSTGRES_PASSWORD in .env` | Add a generated `VIGIL_POSTGRES_PASSWORD` (`openssl rand -hex 24`) to `.env`; if the `pgdata` volume already exists, reset it or `ALTER ROLE vigil PASSWORD ...` inside `db` |
| `/reports` or `/stats` 401 | Sign in at the account dialog (normal account or **Admin** tab), or send `Authorization: Bearer <token>` for automation; stored incidents are not public when auth is configured, in production, or after any account registers |
| `/reports/{id}` 404 for a report you know exists | Normal accounts only see their own records; sign in as that account or as an administrator |
| 401 after an open local workspace suddenly locks | The first normal account was registered, which closes anonymous access to the shared workspace |
| `POST /auth/register` 403 | Self-registration is disabled (`VIGIL_ALLOW_REGISTRATION=false`) or the request is cross-origin |
| `POST /auth/register` 409 | That email already has an account |
| Normal account gets 403 on `/ingest` or `/analyze` | Those routes are administrator-only; use a normal account's `/analyze/image` and `/reports` for its own workspace |
| `/analyze/image` 501 | image built with `VIGIL_VISION=0` |
| `/analyze/image` 500, "could not read image" | corrupt/unsupported upload |
| `/ingest` or `/analyze` 401 | Sign in at **Admin** sign-in, or send `Authorization: Bearer <token>` for automation |
| **Admin** sign-in says password sign-in is not configured | Set `VIGIL_ADMIN_PASSWORD`; only the automation token is configured |
| Sign-in succeeds but the next request is anonymous | In production the cookie requires HTTPS; check the deployment URL and proxy headers, or the session expired/idled out |
| 429 on **Admin sign in** | Too many attempts from this client; wait for the rate-limit window |
| `/analyze/image` 429 | public preview rate limit reached for this client |
| `/chat` 429 | policy-chat rate limit reached for this client; wait for `Retry-After` |
| Chat says **Local policy responder** | Offline `fake` backend is active, the provider failed, the model reply failed citation verification, or `VIGIL_CHAT_VISITOR_MODEL=false` for an anonymous visitor |
| Chat shows **No clause matched** after a photo-only question | The reply was accepted without citing a clause; ask a policy question or mention a clause to get verified citation cards |
| Model chat or assessments fail with an empty completion | A reasoning-heavy provider exhausted the token budget; raise `VIGIL_CHAT_MAX_TOKENS` or `VIGIL_LLM_MAX_TOKENS` |
| Chat shows a notice with the local answer | Provider was unavailable or its reply cited an unknown clause / failed verification; the verified local answer was used instead |
| Empty `reports` on a photo | COCO `yolo11n.pt` is still configured (it has no PPE classes) |
| `pgvector` extension missing | use the `pgvector/pgvector` image, not plain `postgres` |
