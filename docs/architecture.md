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

## Deterministic guardrails

Two rules live outside the model and cannot be prompted away:

* `SEVERITY_FLOOR` — unauthorised zone entry and pedestrian/plant proximity are
  never assessed below `high`.
* `HCS-5.3`-style routing — anything ungrounded, low-confidence or floored is
  sent to a human. The API records the human decision against the event, so the
  audit trail has both the machine output and the sign-off.

## Two documented failures

### 1. The hub clause

The severity matrix (`HCS-5.2`) lists every hazard on site, so it scored highest
on body similarity for *every* PPE query, outranking the specific clause. A
model given that candidate set will happily cite the matrix.

Fix: the reranker now scores **clause-title coverage** at the highest weight
(0.40). Titles are the curated part of a regulatory corpus; a body match is not
enough. Regression test: `tests/test_rerank.py::test_title_match_beats_a_hub_clause_that_mentions_everything`.
Effect: recall@1 0.81 → 0.86, MRR 0.90 → 0.93 on the golden set.

### 2. The confident citation

Early runs retrieved the right clause but the model still cited a different,
invented section number. Prompting harder reduced but never eliminated it.

Fix: `verify_grounding` plus the repair edge. A fabricated citation now costs
one extra model call and, if repeated, is removed and escalated. The eval
records `grounding_rate` on every run.

## Storage

| Table | Purpose |
|---|---|
| `events` | the immutable observation (payload + typed columns) |
| `reports` | the incident report, citation list, confidence, latency, model |
| `reviews` | human decisions with reviewer and timestamp |

The full Pydantic document is stored alongside the typed columns. Queries use
the columns; audits replay the exact JSON the system produced.

Vectors live in `chunks` when `VIGIL_VECTOR_BACKEND=pgvector`, with an HNSW
index over `vector_cosine_ops`. The memory backend mirrors the same interface
and persists to JSON, which is what the tests and demo use.

## Known limits

* Detection: the shipped checkpoint is YOLO11s fine-tuned on 2,801 construction
  site images (mAP50 0.826, helmet 0.903, person 0.839). It is single-frame — no
  tracking — and trained at 640 px on one dataset's camera characteristics, so
  small or distant workers are the failure mode. The detector stays behind a
  protocol, so swapping weights is a config change.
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
