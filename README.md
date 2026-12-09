# Vigil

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

**Live demo:** <https://dipanshuambilkar03--vigil-web.us-east.modal.run/app/>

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

Vigil separates three jobs so each one can be verified independently:

| Stage | Responsibility | Failure mode it prevents |
|---|---|---|
| **Perception** | YOLO + geometry produce *structured facts*: which person, which zone, what overlap, how confident | Vague visual claims that cannot be audited |
| **Grounding** | Hybrid retrieval over the policy corpus, then a verifier that checks every cited clause id and quote against retrieved text | Fabricated regulations |
| **Decision** | A graph that assesses severity, applies a deterministic severity floor, strips ungrounded citations, and routes low-confidence cases to a human | Acting automatically on a guess |

A report is only marked `grounded: true` when every citation resolves to a
retrieved clause **and** its quote appears verbatim in that clause.

## System design

Vigil is a stateless FastAPI service around three domain services: perception,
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
docker compose up -d db
export VIGIL_VECTOR_BACKEND=pgvector
export VIGIL_DATABASE_URL=postgresql+psycopg://vigil:vigil@localhost:5433/vigil
# note: the pgvector store uses the plain DSN internally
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
FastAPI itself — no second process and no JS build. It uses a vendored copy of
[Tabler](https://github.com/tabler/tabler) (MIT) for its base components, so the
page works offline. The workspace is a persistent sidebar and three views: a
frame check, the incident log, and the policy library. A light/dark theme is
available from the sidebar.

No image handy? Click **Use sample**, or open
**<http://localhost:8000/app/?sample=1>** to run the bundled frame on load.

- **Frame check.** Drop one or more photos, watch the queue, and inspect
  detections overlaid on the image. A session summary states what needs
  attention first; each finding shows severity, a plain-language observation,
  and whether the grounding check passed. Required actions and the verbatim
  policy quote sit behind one **Evidence & next steps** expander. Sessions
  export to Markdown. The photo stays pinned beside the findings on desktop.
- **Incidents.** Search and filter the persisted audit trail by severity,
  hazard, or review state; open a report for the full evidence. Review is a
  single level: **Approve** or **Reject** closes the finding, **Escalate** keeps
  it in the queue for a higher-level reviewer, and only findings flagged
  **Needs review** wait in that queue. The log exports to JSON or Markdown.
- **Policy library.** Search the hybrid retrieval layer directly, inspect the
  BM25/vector scores, and ingest new `.md`, `.txt`, or `.pdf` policies. New
  clauses become citable immediately.

![Vigil console: a site frame with PPE detections overlaid, next to three cited incident findings with severity and verification state](docs/demo.png)

That is the whole loop in one console: pixels → boxes → relational rules →
retrieval → severity floor → verified citations → human review.

Runtime details stay out of the safety workflow; the console shows only the
policy count and the incident state a reviewer needs. The default remains the
offline deterministic responder — no external model request is made. Set
`VIGIL_LLM_BACKEND` plus the relevant API key to move reasoning to OpenAI or
Anthropic. An authenticated `/health` still reports the active backends for
operators.

### Where data lives

| Data | Default local path | Production option |
|---|---|---|
| Events, reports, reviews | `vigil.db` (SQLite) | `VIGIL_DATABASE_URL=postgresql+psycopg://…` |
| Policy vectors + chunk text | `data/vector_store.json` | Postgres `chunks` table with pgvector |
| Source policy documents | `data/policies/` | Served from the image or a mounted volume |
| Uploaded photos | Processed in memory, not stored | Same; only the filename is kept in the report |

The SQLite database has three tables: `events` (the structured observation),
`reports` (typed query columns plus the exact Pydantic JSON document), and
`reviews` (an append-only human decision history). `/stats` reads aggregate
counts from those tables; `/reports` and `/reports/{id}` read the audit trail.
The policy index is rebuilt by `vigil ingest`, or on container boot when the
store is empty. For a signed-in administrator, `GET /health` also returns
`database_location`, `vector_location`, and `policies_location` for operators
who need to inspect the running service; anonymous callers only see status,
version, capability flags, and the chunk count.

Inspect the local database directly:

```bash
sqlite3 vigil.db '.tables'
sqlite3 vigil.db 'select event_id, hazard, captured_at from reports order by captured_at desc limit 5;'
```


A 60-second recording plan, with the exact numbers to quote, is in
[`docs/demo-script.md`](docs/demo-script.md).

If the server sets `VIGIL_ADMIN_PASSWORD`, open **Admin sign in** in the sidebar
and enter the password. The server returns a signed HttpOnly session cookie, so
the password is never stored in page scripts or `localStorage`. Visitors can
browse incidents, search policies, upload photos, and see results; signing in
unlocks saving analyses, adding policy documents, and recording review
decisions. The local console needs no credential. `VIGIL_API_KEY` remains
available as an optional bearer token for automation and CI.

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
| `POST /ingest` | Upload policy documents (`.md`, `.txt`, `.pdf`) |
| `GET /search?q=` | Inspect retrieval directly |
| `POST /analyze` | Analyse a recorded frame observation (no GPU needed) |
| `POST /analyze/image` | Public detector preview; saves only for an administrator |
| `GET /reports` | List reports, filter with `?needs_review=true` |
| `POST /reports/{id}/review` | Record `approved`, `rejected`, or `escalated`; escalate keeps the queue open |
| `GET /stats` | Grounding rate, severity mix, review backlog |
| `GET /health` | Public status and capability flags; backend detail for an administrator |
| `GET /ready` | 503 unless the database and vector store answer |

Admin endpoints (`/ingest`, `/analyze`, `/analyze/events`, and
`/reports/{id}/review`) require a signed-in session cookie or
`Authorization: Bearer <key>` when `VIGIL_ADMIN_PASSWORD` or `VIGIL_API_KEY` is
set. `POST /analyze/image` stays public so visitors can try the detector, but
anonymous results are previews and are never written to the incident log. Reads
stay open so health probes and dashboards work without a secret. In production,
`/docs`, `/openapi.json`, and wildcard CORS are disabled, and
`/analyze/image` is rate-limited per client.

---

## Detector

The fine-tuned checkpoint is **YOLO11s**, trained for 60 epochs at 640 px on the
[Roboflow Construction Site Safety](https://universe.roboflow.com/roboflow-universe-projects/construction-site-safety)
dataset (2,801 images, 10 classes, CC BY 4.0). Three classes map into Vigil's
canonical set — `Hardhat → helmet`, `Safety Vest → vest`, `Person → person` —
and `NO-Hardhat` / `NO-Safety Vest` are ignored at inference. The relational rule
in `vision/events.py` decides whether a *specific person* is missing PPE, so the
detector never has to make that judgement itself.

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
one on a ladder without a helmet. Expected output is three grounded reports —
one high-severity helmet violation and two medium-severity vest violations.

---

## Evaluation

`evals/` holds a golden set of policy queries plus labelled hazard events. The
harness measures retrieval (with and without the reranker), grounding and
decision quality:

```bash
uv run python evals/run_evals.py
```

Results on the bundled corpus (21 queries, 4 labelled events, offline hash
embedder — deliberately not flattering numbers):

**Retrieval**

| arm | recall@1 | recall@3 | recall@5 | MRR |
|---|---:|---:|---:|---:|
| no reranker | 0.81 | 1.00 | 1.00 | 0.90 |
| lexical reranker | **0.86** | 1.00 | 1.00 | **0.93** |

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
*every* hazard on site, so it won on body similarity for all four hazard types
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
7 boxes and 3 grounded reports, and both the reports and reviews survive a
container restart.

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
- [`docs/model-card.md`](docs/model-card.md) — intended use, metrics, failure
  modes, privacy.
- [`docs/resume-bullets.md`](docs/resume-bullets.md) — resume wording and the
  three interview stories behind the numbers.

---

## Scope

**In:** single-frame image analysis, policy grounding, severity assessment,
audit trail, human review.

**Out:** live or recorded video tracking, live multi-camera ingest, identity
recognition (deliberately excluded on privacy grounds), model training from
scratch, legal advice. Vigil assists a reviewer; it does not replace sign-off.

The bundled policy corpus is **synthetic** (`HCS-*`, `TMP-*`). It is shaped like
a real manual so the retrieval behaviour is representative. Point the ingester
at the public-domain OSHA corpus for a production deployment.

## License

Code is MIT — see [`LICENSE`](LICENSE). The detector is fine-tuned on the
CC BY 4.0 Construction Site Safety dataset; keep that attribution when
redistributing the weights. The bundled policy corpus is synthetic and not legal
advice.
