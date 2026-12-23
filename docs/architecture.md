# Architecture

## Request path

```
                    ┌──────────────────────────────┐
  frame / video ───►│ vision: YoloDetector         │
                    │  pixels -> normalised boxes  │
                    └──────────────┬───────────────┘
                                   │ FrameObservations (Pydantic)
                    ┌──────────────▼───────────────┐
                    │ vision/events: rules         │
                    │  head-region PPE matching    │
                    │  zone containment (ray cast) │
                    │  proximity to plant          │
                    └──────────────┬───────────────┘
                                   │ SafetyEvent
                    ┌──────────────▼───────────────┐
                    │ agent graph (LangGraph)      │
                    │                              │
                    │  retrieve ──► assess ──┐     │
                    │      ▲          │      │     │
                    │      │          ▼      │     │
                    │      └──── verify ◄────┘     │
                    │             │                │
                    │             ▼                │
                    │          finalize            │
                    └──────────────┬───────────────┘
                                   │ IncidentReport
                    ┌──────────────▼───────────────┐
                    │ FastAPI  +  SQLAlchemy       │
                    │  events / reports / reviews  │
                    └──────────────────────────────┘
```

## Why the split

The boundary between *perception* and *reasoning* is the most important design
decision in the repo. Perception emits facts a reviewer can check: which
detection, which polygon, which overlap score. Reasoning never sees pixels, so
it can be replayed, evaluated and unit-tested without a GPU. The same recorded
observation always produces the same input to the model.

It also means the system degrades gracefully. If the vision extra is absent, or
the detector confidence collapses, the reasoning path still works on recorded
observations (`POST /analyze`). That is how the demo and CI run.

## Grounding, in three layers

1. **Retrieval** returns candidate clauses with their ids.
2. **Prompt** instructs the model to cite only from those candidates.
3. **Verifier** (`agent/tools.py:verify_grounding`) rejects any citation whose
   id is not in the candidate set, and any citation whose quote is not a
   verbatim substring of the clause text.

Layer 3 is the one that makes the guarantee. Layers 1 and 2 only reduce the
error rate. When verification fails, the graph takes one repair edge back to
`assess` with the rejected ids listed explicitly; if the second attempt fails
too, the citations are stripped, confidence is multiplied by 0.6, and the report
is flagged `needs_human_review`.

## Policy chat

The console's policy chat is a server-side proxy, not a browser LLM call.

1. The browser posts the question, up to 8 prior turns, a compact snapshot of the
   current photo (filename, detection/finding summary, severities, required
   actions, and cited clause IDs), and a bounded, metadata-free JPEG thumbnail
   of the active photo to the same-origin `POST /chat` endpoint.
2. `ChatService` retrieves candidate clauses with the same `HybridRetriever`.
   The deterministic responder composes a grounded answer directly from those
   clauses and the structured snapshot; when a real vision model is configured,
   the model receives the photo thumbnail, the snapshot, recent turns marked as
   data, and retrieved clause excerpts. Photo-only answers may have no citations;
   policy answers must cite only retrieved excerpts.
3. A model reply is accepted only if every cited clause ID is in the retrieved
   candidate set, no answer text cites an unknown clause ID, and quotes pass the
   verbatim check. Otherwise the model reply is discarded and the verified local
   answer is returned with a notice; provider failures use the same fallback.
4. Responses carry only the answer, verified citation cards with full clause
   text and document metadata, follow-up questions, grounding/mode flags, and an
   optional notice. The photo thumbnail is never echoed in a reply or stored by
   chat, and provider API keys stay in server environment variables and are
   never sent to the browser or returned by the API.

`VIGIL_CHAT_VISITOR_MODEL` (default `true`) controls whether visitors may reach
the configured provider through that server-side proxy. Set it to `false` to
serve visitors the verified local responder and reserve model-backed chat for
signed-in administrators. `POST /chat` is rate-limited per client (30 requests
per 300 seconds by default).

## Deterministic guardrails

Rules that live outside the model and cannot be prompted away:

* `SEVERITY_FLOOR` — helmet missing is never below `high`; vest and mask missing
  are never below `medium`; unauthorised zone entry is never below `high`; and
  pedestrian/moving-plant proximity is never below `critical`.
* Ruled section `HCS-5.3`-style routing — anything ungrounded, low-confidence,
  floored, critical or citing an off-topic clause is sent to a human. The API
  records the human decision against the event, so the audit trail has both the
  machine output and the sign-off.
* **Citation enrichment and rule checks** — every citation is hydrated with the
  full clause text, source-document metadata (title, owner, revision, status,
  section path, synthetic flag), verified/quote-verified/applicable flags, plus
  an explicit list of rule checks (`citation_resolution`, `quote_verbatim`,
  `clause_applicability`, `severity_floor`, `human_review`). Legacy stored
  reports are hydrated on read so the console and API stay readable.

## Two documented failures

### 1. The hub clause

The severity matrix (`HCS-5.2`) lists every hazard on site, so it scored highest
on body similarity for *every* PPE query, outranking the specific clause. A
model given that candidate set will happily cite the matrix.

Fix: the reranker now scores **clause-title coverage** at the highest weight
(0.40). Titles are the curated part of a regulatory corpus; a body match is not
enough. Regression test: `tests/test_rerank.py::test_title_match_beats_a_hub_clause_that_mentions_everything`.
Effect: recall@1 0.83 → 0.87, MRR 0.91 → 0.94 on the golden set.

### 2. The confident citation

Early runs retrieved the right clause but the model still cited a different,
invented section number. Prompting harder reduced but never eliminated it.

Fix: `verify_grounding` plus the repair edge. A fabricated citation now costs
one extra model call and, if repeated, is removed and escalated. The eval
records `grounding_rate` on every run.

## Storage

| Table | Purpose |
|---|---|
| `events` | the immutable observation (payload + typed columns); `owner_id` links normal-user rows to `users.id`, `NULL` is the administrator/deployment workspace and legacy rows |
| `reports` | the incident report, citation list, confidence, latency, model; scoped through its event's owner |
| `reviews` | human decisions with reviewer and timestamp; scoped through its event's owner |
| `users` | normal email/password accounts; only salted scrypt password hashes are stored |
| `admin_sessions` | server-side admin sessions: SHA-256 token hash, credential fingerprint, expiry, idle timestamp, revocation |
| `user_sessions` | server-side normal-account sessions: user id, SHA-256 token hash, expiry, idle timestamp, revocation |

The full Pydantic document is stored alongside the typed columns. Queries use
the columns; audits replay the exact JSON the system produced.

Vectors live in `chunks` when `VIGIL_VECTOR_BACKEND=pgvector`, with an HNSW
index over `vector_cosine_ops`. The memory backend mirrors the same interface
and persists to JSON, which is what the tests and demo use.

## Storage security and isolation

Normal users register email/password accounts (`VIGIL_ALLOW_REGISTRATION`
defaults to `true`) and receive an owner-scoped private workspace. Events carry
a nullable `owner_id`; normal-user uploads create owner-namespaced deterministic
event IDs, and normal-user `/reports`, `/reports/{id}`, review, and `/stats`
queries filter by that owner. Foreign or missing report IDs return `404` and
normal-user reviews are attributed to the signed-in email. Administrators see
the deployment-wide workspace, including `owner_id = NULL` legacy rows, and
can review any report. Anonymous stored-data access returns `401` whenever auth
is configured, in production, or once any normal user exists. A credential-free
local non-production workspace opens only while zero normal users exist;
registering the first normal account closes it.

Both session types use opaque random tokens in an `HttpOnly` cookie; only the
SHA-256 token hash is persisted, in `admin_sessions` or `user_sessions`, with
absolute expiry, idle timeout, logout/switch revocation, and (for admins) a
credential fingerprint that invalidates sessions when the admin password or
session secret rotates. Normal-account passwords are stored only as salted
scrypt hashes. Uploaded photos are processed in memory and never written to
disk, and policy chat is browser-ephemeral: `POST /chat` persists neither the
question nor the answer.

SQLite files and the memory vector store are created `0600`; SQLite connections
enable foreign keys, `busy_timeout`, and `secure_delete`; vector updates use an
atomic temp-file replace. PostgreSQL production requires an explicit TLS mode
(`VIGIL_DATABASE_SSL_MODE` or `sslmode` in the URL), which is also applied to
the pgvector connection. Shared policy browse/search, local verified chat,
readiness probes, and non-persisting anonymous photo previews remain public.

## Known limits

* Detection: the shipped checkpoint is YOLO11s fine-tuned on 2,801 construction
  site images (mAP50 0.826; helmet 0.903, mask 0.924, vest 0.908, person 0.839)
  with all ten dataset classes mapped. It is single-frame — no tracking — and
  trained at 640 px on one dataset's camera characteristics, so small or distant
  workers are the failure mode. The detector stays behind a protocol, so swapping
  weights is a config change.
* PDF ingestion is page-level, not clause-level. A layout parser (docling) is
  the upgrade path; the chunker already supports clause ids.
* The offline embedder is a hashing bag-of-words. It is deterministic and fast,
  but it has no morphology: `retained` does not match `retention`. Production
  uses `text-embedding-3-small`.
* Single worker, single connection for pgvector. Fine for a demo; a pool is the
  first production change.
* `interrupt()`-based durable human review is not wired; review is an explicit
  API call. The compiled graph is checkpointer-enabled, so this is a small step.

## Next steps, ordered by value

1. Video ingestion with tracking and dwell-time rules, so one worker missing a
   helmet becomes one event, not one per frame.
2. Cross-encoder reranker, measured against the lexical arm.
3. LangGraph `interrupt()` for resumable review.
4. Multi-camera ingest with a queue.
5. Retrain at `imgsz=960` or tile frames to lift small-object recall.
