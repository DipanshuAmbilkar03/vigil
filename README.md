# ClearCite

**Vision-grounded safety compliance copilot.** Turns site photos into
policy-cited incident drafts in seconds.

```
footage ──► YOLO + OpenCV ──► structured hazard event
                                    │
                                    ▼
                     LangGraph agent: retrieve → assess → verify → report
                                    │
                                    ▼
                     SQLite / Postgres audit trail   ──►  human review
```

[![CI](https://github.com/DipanshuAmbilkar03/vigil/actions/workflows/ci.yml/badge.svg)](https://github.com/DipanshuAmbilkar03/vigil/actions/workflows/ci.yml)

<!-- **Live demo:** <https://dipanshuambilkar03--vigil-web.us-east.modal.run/app/> -->

---

## Problem

Sites run 24/7 CCTV and review almost none of it. Compliance depends on periodic
walkthroughs and paper checklists, so violations are discovered weeks late, and
the reports that do get written are inconsistent and cite regulations from
memory.

Pointing a general-purpose LLM at a frame makes this worse: it will state a
violation and invent a clause number. A confidently wrong citation is less
useful than no tool at all, because it cannot be checked.

## Approach

ClearCite separates three jobs so each one can be verified independently:

| Stage | Responsibility | Failure mode it prevents |
|---|---|---|
| **Perception** | YOLO + geometry produce *structured facts*: which person, which zone, what overlap, how confident | Vague visual claims that cannot be audited |
| **Grounding** | Hybrid retrieval over the policy corpus, then a verifier that checks every cited clause id and quote against retrieved text | Fabricated regulations |
| **Decision** | A graph that assesses severity, applies a deterministic severity floor, strips ungrounded citations, and routes low-confidence cases to a human | Acting automatically on a guess |

A report is only marked `grounded: true` when every citation resolves to a
retrieved clause **and** its quote appears verbatim in that clause.

## System design

ClearCite is a FastAPI service around three domain services: perception,
grounded reasoning, and deterministic policy enforcement. The local and
production profiles differ only in their adapters.

```mermaid
flowchart TB
    subgraph Clients["Clients"]
        UI["Safety console<br/>Frame check · Incidents · Policy library"]
        EDGE["Edge box / API client<br/>recorded observations"]
        CLI["CLI + eval suite"]
    end

    subgraph App["Application boundary — FastAPI"]
        API["REST API<br/>auth · validation · upload limits"]
        STATIC["Static console<br/>/app"]
        PROBES["/health · /ready · /stats"]
    end

    subgraph Domain["Domain services"]
        PER["Perception<br/>YOLO11s · OpenCV · geometry rules"]
        AGENT["LangGraph agent<br/>retrieve → assess → verify → finalize"]
        GUARD["Guardrails<br/>citation verifier · severity floor · review routing"]
        RET["Hybrid retriever<br/>BM25 + dense → RRF → rerank"]
    end

    subgraph Adapters["Adapters"]
        LLM["LLM<br/>offline fake · OpenAI · Anthropic"]
        EMB["Embeddings<br/>hash · OpenAI"]
        VEC["Vector store<br/>JSON · pgvector"]
        REPO["Repository<br/>SQLAlchemy"]
    end

    subgraph State["State & artifacts"]
        DB[("SQLite / PostgreSQL<br/>events · reports · reviews")]
        IDX[("Policy index<br/>chunks + embeddings")]
        POL["Policy corpus<br/>MD · TXT · PDF"]
        ING["Ingestion<br/>parse · chunk · embed"]
        W["YOLO11s weights<br/>+ label map"]
    end

    UI --> STATIC
    UI --> API
    EDGE --> API
    CLI --> API
    API --> PER
    API --> AGENT
    API --> REPO
    API --> PROBES

    PER -->|SafetyEvent| AGENT
    AGENT -->|query| RET
    RET -->|top-k clauses| AGENT
    RET --> EMB
    RET --> VEC
    AGENT -->|prompt| LLM
    LLM -->|JSON assessment| AGENT
    AGENT --> GUARD
    GUARD --> REPO
    REPO --> DB
    VEC --> IDX
    POL --> ING
    ING --> IDX
    W --> PER
    PROBES -.-> DB
    PROBES -.-> IDX
```

The important boundary is between generation and verification: the model
receives only retrieved clauses, and `verify_grounding()` decides whether the
returned citation IDs and quotes survive.

---

## Quickstart (no API key, no GPU)

The repo ships with a deterministic policy responder and a hash embedder, so the
whole pipeline runs offline:

```bash
uv sync --extra dev
uv run vigil ingest data/policies
uv run vigil analyze data/samples/north-03-hazard.json
uv run pytest
```

Run the API:

```bash
uv run vigil serve --reload
curl -s localhost:8000/health | jq
curl -s -X POST localhost:8000/analyze \
  -H 'content-type: application/json' \
  --data @data/samples/north-03-hazard.json | jq '.[0]'
```

With real models:

```bash
cp .env.example .env      # set VIGIL_LLM_BACKEND / keys
uv sync --extra vision    # adds ultralytics + opencv (~350 MB with CPU torch)
uv run vigil ingest data/policies --replace
```

Production storage:

```bash
export VIGIL_POSTGRES_PASSWORD="$(openssl rand -hex 24)"   # also add to .env for Compose
docker compose up -d db
export VIGIL_VECTOR_BACKEND=pgvector
export VIGIL_DATABASE_URL="postgresql+psycopg://vigil:${VIGIL_POSTGRES_PASSWORD}@localhost:5433/vigil"
# Compose's bundled Postgres is private and has TLS off; use verify-full for external DBs.
export VIGIL_DATABASE_SSL_MODE=disable
uv run vigil ingest data/policies --replace
```

---

## Console

```bash
uv sync --extra dev --extra vision
export VIGIL_YOLO_MODEL=models/vigil-ppe-yolo11s.pt
export VIGIL_YOLO_LABEL_MAP=models/label_map.json
uv run vigil serve
```

Open **<http://localhost:8000/app/>**. The console is a static page served by
FastAPI itself — no second process and no JS build. Typography uses locally
vendored **Inter** and **Newsreader** (both SIL OFL), so the page works offline
with no CDN. The workspace is a Graphite dark canvas with a darker quiet
sidebar — wordmark, search, **New image**, view navigation, policies and recent
checks and a profile row — and a rounded composer. Before a photo is loaded,
the canvas shows a centered headline, three photo actions (upload, site camera,
sample frame), and a rounded pill-shaped chat composer; a frame opens a
single centered chat column: the annotated photo first, a clickable report
row below it that expands into the findings and evidence, then the chat
turns (your questions right-aligned, answers with citations below them) all
scrolling together in that one column, with the composer stuck to the
column's bottom edge like a chat app. The
sidebar collapses on desktop, becomes a drawer on mobile, and holds
**Settings** and the optional light-theme toggle. Settings
exposes five dark palettes — Graphite (default), Midnight Navy, Deep Pine, Warm
Espresso, and the original Black — plus Light mode; both choices persist in the
browser. **New image** clears the active check and chat into a
fresh home canvas. **Add policies** lives in the account dialog and the Policy
library header; it opens the ingest dialog for signed-in administrators and
asks other users to sign in when authentication is configured. The same dialog
offers **Sign in** and **Create account** tabs for normal email/password
accounts; each account has a private workspace for its own photos, findings,
reviews, and chat.

### Current UI

| Home canvas | Photo + report workspace |
|---|---|
| ![Home canvas with centered headline, three photo actions, and a pill-shaped policy composer on the Graphite palette](docs/screenshots/home.png) | ![Single-column workspace with the site photo above a clickable Report row and the policy composer pinned at the bottom](docs/screenshots/workspace.png) |
| Centered headline, three photo actions, and a pill-shaped policy composer. | The photo scrolls above a clickable **Report** row, while the composer stays pinned at the bottom. |

| Report disclosure | Grounded policy chat |
|---|---|
| ![Expanded report finding showing required actions, rule-check rows, and the top of a verified HCS-2.2 policy basis card](docs/screenshots/report.png) | ![Policy chat reply about the face-covering finding with a verified HCS-2.5 citation card above the pinned composer](docs/screenshots/chat.png) |
| Findings expand into required actions, five rule checks, and verified policy cards without moving the composer. | Chat turns open in a scrollable panel above the composer, with grounded answers and verified citation cards. |

| Settings and dark palettes | Light mode |
|---|---|
| ![Settings dialog listing Graphite, Midnight Navy, Deep Pine, Warm Espresso, and Black palettes plus the Light mode switch](docs/screenshots/settings.png) | ![Light mode workspace showing the expanded report, rule checks, and pinned composer on the bright paper theme](docs/screenshots/light.png) |
| Five dark palettes — Graphite (default), Midnight Navy, Deep Pine, Warm Espresso, and Black — plus Light mode. | Light mode keeps the same workspace layout and returns to the saved dark palette when toggled back. |

<p align="center">
  <img src="docs/screenshots/mobile.png" width="300" alt="Mobile workspace: the site photo above a grounded chat reply with the composer pinned to the bottom" />
  <br />
  <sub>Mobile drawer layout with the chat panel and composer staying reachable.</sub>
</p>

<details>
<summary><strong>Legacy UI (pre-redesign, preserved for comparison)</strong></summary>

The original side-by-side console — from before the ClearCite rebrand and
workspace redesign — is archived at
[`docs/screenshots/legacy-console.png`](docs/screenshots/legacy-console.png).
It predates the single-column workspace, pinned composer, clickable report
disclosure, and Graphite palette system, and still shows the earlier Vigil
wordmark.

![Legacy console from the original Vigil UI with a side-by-side report and chat layout](docs/screenshots/legacy-console.png)

</details>

No image handy? Click **Use sample**, or open
**<http://localhost:8000/app/?sample=1>** to run the bundled frame on load.

- **Frame check.** Drop one or more photos, watch the queue, and inspect
  detections overlaid on the image. After upload the photo appears first, with
  a clickable **Report** row below it; clicking the row reveals the report.
  A session summary states what needs
  attention first; each finding shows severity, a plain-language observation,
  and whether the grounding check passed. Required actions, rule checks
  (citation resolution, verbatim quote, clause applicability, severity floor,
  human review), and readable policy cards — full clause text, document
  metadata, verbatim quote, verification badges — sit behind one **Evidence &
  next steps** expander. Sessions export to Markdown. The photo stays above
  the report on desktop and mobile.
- **Policy chat.** With a photo loaded, the grounded chat composer is pinned at
  the bottom of the workspace while the photo and report scroll above it. It
  answers both photo questions ("What
  is happening in this photo?" / "What should I do first?") and rules and
  regulations questions. On the home canvas it answers from the indexed policy
  library under the centered headline; in the workspace it uses the active
  photo plus that frame's findings as context, and chat turns open in a
  scrollable panel just above the pinned composer. Replies
  render as chat text with verified citation cards (quoted clause, full text,
  document metadata, **Verified**, **Verbatim quote**, **Applicable clause**),
  starter questions before the first turn, and clickable follow-ups after each
  answer. Ask about a specific finding ("What about the face covering?"), the
  picture itself, or the policy in general ("When is human review required?").
  Photo-only answers may carry no citations; policy answers never invent a rule,
  and if no indexed clause matches, the assistant says so.
- **Incidents.** Search and filter the persisted audit trail by severity,
  hazard, or review state; open a report for the full evidence. Review is a
  single level: **Approve** or **Reject** closes the finding, **Escalate** keeps
  it in the queue for a higher-level reviewer, and only findings flagged
  **Needs review** wait in that queue. The log exports to JSON or Markdown.
- **Policy library.** Opens on the whole policy library grouped by source
  document, showing each clause's full text, owner/revision/status metadata,
  hazard tags, and a notice that the bundled corpus is synthetic. Search the
  hybrid retrieval layer directly, toggle the BM25/vector scores, and use
  **Add policies** to ingest new `.md`, `.txt`, or `.pdf` policies. New clauses
  become citable immediately.

That is the whole loop in one console: pixels → boxes → relational rules →
retrieval → severity floor → verified citations → policy chat → human review.

Runtime details stay out of the safety workflow; the console shows only the
policy count and the incident state a reviewer needs. The default remains the
offline deterministic responder — no external model request is made. Set
`VIGIL_LLM_BACKEND` plus the relevant API key to move reasoning to OpenAI,
Anthropic, or any OpenAI-compatible endpoint (for example Meta Muse with
`VIGIL_OPENAI_BASE_URL=https://api.meta.ai/v1` and a Muse model). An
authenticated `/health` still reports the active backends for operators.

**Policy chat stays server-side.** The browser sends the question, the last few
turns, and a compact snapshot of the current photo analysis (filename, detection
summary, finding labels/severities/actions and cited clause IDs) to the
same-origin `POST /chat` endpoint. When a photo is loaded, it also sends a
bounded, metadata-free JPEG thumbnail of that active frame so a configured
vision model can answer photo questions; the default local responder ignores
the thumbnail and uses only the structured snapshot. Provider API keys are read
from the server environment and are never embedded in HTML/JS, sent to the
browser, or returned in a response. `ChatService` answers policy questions from
the indexed clauses through the same hybrid retriever; a model reply is accepted
only when every cited clause ID exists in the retrieved candidates and its text
passes verification. Unknown clauses, unverifiable quotes, or provider failures
fall back to the deterministic local responder with a notice. `POST /chat`
requires sign-in in authenticated deployments (401 for visitors; the console
opens its sign-in dialog) and is rate-limited per client; set
`VIGIL_ALLOW_ANONYMOUS_CHAT=true` to restore anonymous chat, where
`VIGIL_CHAT_VISITOR_MODEL=false` additionally reserves provider-backed replies
for signed-in accounts. Chat is ephemeral: history lives only in the browser tab,
is cleared on sign-out/account switch, and is never stored in the database.

### Where data lives

| Data | Default local path | Production option |
|---|---|---|
| Events, reports, reviews, users, sessions | `vigil.db` (SQLite) | `VIGIL_DATABASE_URL=postgresql+psycopg://…` |
| Policy vectors + chunk text | `data/vector_store.json` | Postgres `chunks` table with pgvector |
| Source policy documents | `data/policies/` | Served from the image or a mounted volume |
| Uploaded photos | Processed in memory, not stored | Same; only the filename is kept in the report |
| Chat history | Browser tab only, never persisted | Same; the active-frame thumbnail is sent to the model and not stored |

The relational database has six tables: `events` (the structured observation),
`reports` (typed query columns plus the exact Pydantic JSON document),
`reviews` (an append-only human decision history), `users` (normal
email/password accounts with salted scrypt password hashes), `admin_sessions`
(server-side administrator sessions), and `user_sessions` (server-side normal
account sessions). `events.owner_id` references `users.id` for normal-user
uploads; `NULL` marks the deployment/admin workspace, including legacy rows.
Normal users only list, read, review, and aggregate their own records; foreign
or missing report IDs return `404`, and reviews are attributed to the account
email. Administrators see every owner's records. `/stats` reads aggregate
counts from those tables; `/reports` and `/reports/{id}` read the audit trail.
The policy index is rebuilt by `vigil ingest`, or on container boot when the
store is empty. For a signed-in administrator, `GET /health` also returns
`database_location`, `vector_location`, and `policies_location` for operators
who need to inspect the running service; anonymous callers only see status,
version, capability flags, and the chunk count.

Security boundaries in the storage layer:

- **Sessions are server-side and revocable.** Administrators and normal users
  hold a random opaque token in an `HttpOnly`, `SameSite=Lax` cookie (also
  `Secure` in production); only its SHA-256 hash is stored, in
  `admin_sessions` or `user_sessions`, with an absolute expiry, idle timestamp,
  and revocation marker. Logout revokes the row, switching accounts revokes the
  previous cookie's session, sessions idle out after 60 minutes by default, and
  admin sessions also carry a credential fingerprint so rotating
  `VIGIL_ADMIN_PASSWORD` or `VIGIL_SESSION_SECRET` invalidates them. The legacy
  stateless signed-cookie format is no longer accepted.
- **Normal accounts are isolated.** Self-registration stores only a salted
  scrypt password hash (close it with `VIGIL_ALLOW_REGISTRATION=false`). Each
  normal user's uploads, reports, reviews, and statistics are scoped by
  `events.owner_id`; deterministic event IDs are namespaced per owner so the
  same filename cannot collide or overwrite another account's row. Missing,
  anonymous, and foreign IDs return `401`/`404` without revealing existence;
  administrator routes (`/ingest`, `/analyze`, `/analyze/events`, `/auth/me`)
  reject normal-user sessions. A credential-free local `dev` workspace stays
  open only while there are zero normal users; creating the first account
  closes anonymous access, and `VIGIL_ENV=prod` never opens a shared workspace.
- **Photos and chat stay private.** Uploaded photos are decoded, oriented,
  stripped of metadata, and processed in memory; they are never written to disk
  or the database, and only filename/report metadata is kept. Chat history is
  ephemeral in the browser, `POST /chat` stores nothing, and the binary is
  cleared from client state on auth transitions. The policy library and search
  index are shared deployment data, not user records.
- **SQLite files are private.** Database files are created/opened as `0600`;
  every connection enables `foreign_keys`, `busy_timeout`, and
  `secure_delete`. Deleting an event cascades its reports and reviews.
- **Vector files are private and atomically replaced.** The memory store writes
  a `0600` temporary file and replaces `data/vector_store.json` atomically;
  existing files are tightened to `0600` on load.
- **PostgreSQL TLS is explicit.** Effective PostgreSQL DSNs carry
  `sslmode`/`sslrootcert` from `VIGIL_DATABASE_SSL_MODE` /
  `VIGIL_DATABASE_SSL_ROOT_CERT`; `VIGIL_ENV=prod` refuses to start with
  PostgreSQL until a TLS mode is chosen. Compose requires a generated
  `VIGIL_POSTGRES_PASSWORD` instead of a default credential.
- **Public vs authenticated access.** When auth is configured, stored incident
  reads and statistics require a signed-in account (own records) or an
  administrator (deployment-wide); the public policy library, search,
  non-persisting photo previews, and local verified chat stay available to
  visitors.

Inspect the local database directly:

```bash
sqlite3 vigil.db '.tables'
sqlite3 vigil.db 'select event_id, hazard, captured_at from reports order by captured_at desc limit 5;'
```


A 60-second recording plan, with the exact numbers to quote, is in
[`docs/demo-script.md`](docs/demo-script.md).

Open the account dialog from the sidebar profile to **Create account** or
**Sign in** with an email and password. If the server sets
`VIGIL_ADMIN_PASSWORD`, the **Admin** tab signs in an administrator with the
password. The server stores only hashed random session tokens and returns them
in an `HttpOnly` cookie, so passwords and tokens never live in page scripts or
`localStorage`. Normal accounts see only their own saved analyses, reviews, and
statistics; shared policy browsing/search remain available to visitors, while
image analysis and chat require sign-in. Administrators see the deployment-wide incident log,
ingest policies, review any report, and see backend detail in `/health`
(and, when `VIGIL_CHAT_VISITOR_MODEL=false`, signed-in accounts keep
provider-backed chat while visitors get the verified local responder). A local
`dev` workspace with no admin credential stays open only until the first
normal account registers; `VIGIL_ENV=prod` always requires an account or admin
credential. `VIGIL_API_KEY` remains available as an optional bearer token for
automation and CI.

> Legacy `/demo` URLs redirect (308) to `/app`, preserving the query string.

---

## Design decisions

**Clause-aware chunking.** A chunk never crosses a clause boundary. A citation
must point at exactly one clause, and recursive splitters routinely produce
chunks that span two — which is how you end up with a quote that cannot be found
in either.

**Two retrieval arms, fused with RRF.** Dense embeddings miss exact clause
identifiers; BM25 nails them. `HCS-4.1` is a token, not a concept. Reciprocal
Rank Fusion avoids the score-normalisation problem between cosine and BM25.

**A real reranker, not a stub.** Term-coverage over the candidate plus an exact
clause-id boost. It is the highest-value signal for regulatory text and it is
measurable (see `evals/`).

**Verification in code, not in the prompt.** Prompts asking a model not to
hallucinate reduce the rate; they do not bound it. `verify_grounding()` rejects
any citation whose id is absent from the retrieved set or whose quote is not a
verbatim substring, and forces a repair round. Unrepaired output loses its
citations and is marked for human review.

**Deterministic guardrails outside the model.** Unauthorised zone entry and
pedestrian/plant proximity can never be assessed below `high`, whatever the
model says. A model cannot talk its way out of a severity floor.

**Framework at the edges, pure functions in the middle.** The graph nodes are
plain functions. LangGraph composes them when available; a sequential runner
does the same when it is not. Tests never depend on the framework, and the two
paths cannot drift.

---

## Layout

```
src/vigil/
├── vision/     YOLO adapter, geometry, detections -> SafetyEvent
├── rag/        clause-aware chunking, BM25, pgvector/memory stores, RRF, rerank
├── llm/        provider interface, OpenAI, Anthropic, offline policy responder
├── agent/      prompts, node functions, LangGraph assembly, pipeline runner
├── api/        FastAPI routes, composition root, operations console (static/)
└── db.py       events, reports, reviews (SQLAlchemy 2.0)

training/       Kaggle notebook: YOLO11s PPE fine-tune -> weights + label map
```

## API

| Endpoint | Purpose |
|---|---|
| `POST /auth/register` | Create a normal email/password account and sign it in; close with `VIGIL_ALLOW_REGISTRATION=false` |
| `POST /auth/login` | Sign in an administrator (`password`) or normal account (`email` + `password`); sets the HttpOnly session cookie |
| `POST /auth/logout` | Revoke the current cookie's session and clear it |
| `GET /auth/status` | Auth requirement, sign-in method, and the signed-in principal's role/email |
| `POST /ingest` | Upload policy documents (`.md`, `.txt`, `.pdf`); administrator only |
| `GET /search?q=` | Inspect retrieval directly |
| `GET /policies` | Read the full policy library grouped by document with clause metadata |
| `POST /analyze` | Analyse a recorded frame observation (administrator only) |
| `POST /analyze/events` | Analyse pre-built events from an edge worker (administrator only) |
| `POST /analyze/image` | Public detector preview; saves owner-scoped records for any signed-in normal account or administrator |
| `POST /chat` | Grounded photo/policy chat over the indexed clauses; ephemeral, server-side model proxy, rate-limited |
| `GET /reports` | List reports, filter with `?needs_review=true`; own records for a normal user, all for an administrator |
| `GET /reports/{id}` | Report detail and review history; own records for a normal user, all for an administrator; foreign/missing IDs return `404` |
| `POST /reports/{id}/review` | Record `approved`, `rejected`, or `escalated`; own reports for normal users (reviewer forced to account email), any for an administrator |
| `GET /stats` | Grounding rate, severity mix, review backlog; own totals for a normal user, deployment-wide for an administrator |
| `GET /health` | Public status and capability flags; backend detail for an administrator |
| `GET /ready` | 503 unless the database and vector store answer |

Admin endpoints (`/ingest`, `/analyze`, `/analyze/events`, `/auth/me`) require
an administrator session cookie or `Authorization: Bearer <key>` when
`VIGIL_ADMIN_PASSWORD` or `VIGIL_API_KEY` is set; normal-user sessions receive
`403`. Normal accounts use their own server-side session cookie and can only
read or review their own stored records. Stored-data endpoints return `401`
anonymously whenever auth is configured, production requires auth, or any
normal account exists. `POST /analyze/image` stays public so visitors can try
the detector, but anonymous results are previews and are never written to the
incident log. Policy reads (`/policies`, `/search`), `/health`, and `/ready`
stay public; `POST /chat` requires sign-in in authenticated deployments. It
never accepts credentials from the browser and is rate-limited per client; it
answers from the indexed clauses and keeps provider keys strictly on the
server. With `VIGIL_CHAT_VISITOR_MODEL=false` (and anonymous chat opted in via
`VIGIL_ALLOW_ANONYMOUS_CHAT=true`), anonymous visitors get the verified local
responder and only signed-in accounts (normal or administrator) can reach the
configured model. In production,
`/docs`, `/openapi.json`, and wildcard CORS are disabled, and `/analyze/image`
is rate-limited per client.

---

## Detector

The fine-tuned checkpoint is **YOLO11s**, trained for 60 epochs at 640 px on the
[Roboflow Construction Site Safety](https://universe.roboflow.com/roboflow-universe-projects/construction-site-safety)
dataset (2,801 images, 10 classes, CC BY 4.0). All ten classes map into ClearCite's
canonical set — `Hardhat → helmet`, `Mask → mask`, `Safety Vest → vest`,
`Person → person`, `Safety Cone → cone`, `machinery → machinery`,
`vehicle → vehicle`, and the explicit negatives `NO-Hardhat → no_helmet`,
`NO-Mask → no_mask`, `NO-Safety Vest → no_vest`. The relational rules in
`vision/events.py` decide whether a *specific person* is missing PPE from box
geometry and explicit negative evidence, so the detector never has to make that
judgement itself.

| model | mAP50 | mAP50-95 | helmet AP50 | person AP50 | vest AP50 |
|---|---:|---:|---:|---:|---:|
| yolo11n (COCO, zero-shot) | not measured | — | — | — | — |
| yolo11s + PPE fine-tune (60 ep) | **0.826** | 0.541 | 0.903 | 0.839 | 0.908 |

Measured on the dataset's validation split (114 images, 593 boxes): precision
0.897, recall 0.766. That split also drove best-checkpoint selection, so treat
0.826 as an optimistic estimate — the 82-image test split was never used. The
weakest classes are `vehicle` (0.653) and `NO-Hardhat` (0.740) — both rare and
visually ambiguous at 640 px.

> The number that matters is `helmet AP50`, not the headline mAP: a model at
> 0.85 overall with 0.52 on helmets is not a safety model.

Weights are not committed (see `.gitignore`). Drop them into `models/` and run
the detector on a frame:

```bash
export VIGIL_YOLO_MODEL=models/vigil-ppe-yolo11s.pt
export VIGIL_YOLO_LABEL_MAP=models/label_map.json
uv run vigil detect data/samples/site-two-workers.jpg
```

That sample is a held-out frame from the same dataset (CC BY 4.0): two workers,
one wearing a helmet and one without head protection, with vest and face-covering
negative detections. Expected output is four grounded reports — one high-severity
helmet violation, one medium-severity face-covering violation, and two
medium-severity vest violations.

---

## Evaluation

`evals/` holds a golden set of policy queries plus labelled hazard events. The
harness measures retrieval (with and without the reranker), grounding and
decision quality:

```bash
uv run python evals/run_evals.py
```

Results on the bundled corpus (23 queries, 4 labelled events, offline hash
embedder — deliberately not flattering numbers):

**Retrieval**

| arm | recall@1 | recall@3 | recall@5 | MRR |
|---|---:|---:|---:|---:|
| no reranker | 0.83 | 1.00 | 1.00 | 0.91 |
| lexical reranker | **0.87** | 1.00 | 1.00 | **0.94** |

**Decisions**

| metric | value |
|---|---:|
| grounding rate (verbatim quote verified) | 1.00 |
| citation accuracy (correct clause for hazard) | 1.00 |
| severity floor violations | 0 |
| ungrounded reports presented as fact | 0 |

`recall@5` is already 1.00 before reranking, so the reranker's contribution is
precision at the top of the list — which is exactly what a model attends to.

---

## Two failures worth reading about

**1. The severity matrix outranked every specific clause.** `HCS-5.2` mentions
*every* hazard on site, so it won on body similarity for all five hazard types
— and the model dutifully cited the matrix instead of `HCS-2.2`. Fix: weight
clause-*title* coverage at 0.40 in the reranker, because titles are the curated
signal in regulatory text. Regression test:
`tests/test_rerank.py::test_title_match_beats_a_hub_clause_that_mentions_everything`.

**2. The model cited clauses it was never given.** Retrieval was right; the
citation was invented, with a realistic-looking section number. Prompting
harder reduced the rate but did not bound it. Fix: `verify_grounding()` rejects
any id absent from the candidate set and any quote that is not a verbatim
substring, then forces one repair round. Unrepaired output is stripped of
citations, confidence is multiplied by 0.6, and the report is escalated to a
human.

Both are covered by tests and both are visible in the eval output.

---

## Deploy

**Public demo:** <https://dipanshuambilkar03--vigil-web.us-east.modal.run/app/>
— deployed on Modal with a volume-backed SQLite database and policy index. The
free container makes no model-provider call, so report prose comes from the
deterministic responder; detection, retrieval, citation verification, severity
rules, and human review all run for real. Detection on the sample image yields
7 detections and 4 grounded reports (one high-severity helmet finding, one
medium face-covering finding, and two medium vest findings), and both the
reports and reviews survive a container restart.

One container and one optional Postgres service. The default profile is SQLite +
an in-process vector index; two environment variables switch it to Postgres +
pgvector.

```bash
cp .env.example .env          # set VIGIL_ADMIN_PASSWORD and, for real models, provider keys
docker compose up -d --build
curl -s localhost:8000/ready
```

The image runs as a non-root user, ships the vision extra by default, seeds the
policy corpus on boot, and exposes `/health` and `/ready`. It downloads the
fine-tuned weights and label map from the release, verifies their SHA-256, and
bakes them into `/app/models`; Compose can still mount `./models` to override
them. CI exercises all three paths: the SQLite/memory pipeline, the
Postgres/pgvector Compose stack, and the vision container itself (started,
seeded, queried). A `v*` tag builds the image, runs that container smoke test,
and publishes to GHCR through
[`.github/workflows/release.yml`](.github/workflows/release.yml).

- [`docs/deployment.md`](docs/deployment.md) — environment matrix, Compose,
  managed platforms, security checklist, troubleshooting.
- [`docs/specs/production-readiness.md`](docs/specs/production-readiness.md) —
  requirement IDs and acceptance tests for the production v1 slice.
- [`docs/product-strategy.md`](docs/product-strategy.md) — users, flaws,
  business model, and scaling roadmap.
- [`docs/model-card.md`](docs/model-card.md) — intended use, metrics, failure
  modes, privacy.
- [`docs/resume-bullets.md`](docs/resume-bullets.md) — resume wording and the
  three interview stories behind the numbers.

---

## Scope

**In:** single-frame image analysis, policy grounding, grounded policy chat,
severity assessment, audit trail, human review.

**Out:** live or recorded video tracking, live multi-camera ingest, identity
recognition (deliberately excluded on privacy grounds), model training from
scratch, legal advice. ClearCite assists a reviewer; it does not replace sign-off.

The bundled policy corpus is **synthetic** (`HCS-*`, `TMP-*`). It is shaped like
a real manual so the retrieval behaviour is representative. Point the ingester
at the public-domain OSHA corpus for a production deployment.

## License

Code is MIT — see [`LICENSE`](LICENSE). The detector is fine-tuned on the
CC BY 4.0 Construction Site Safety dataset; keep that attribution when
redistributing the weights. The bundled policy corpus is synthetic and not legal
advice.
