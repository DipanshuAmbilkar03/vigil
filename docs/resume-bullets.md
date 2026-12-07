# Resume material

Copy the bullets, keep the numbers, and be ready to defend each one.

## Project line

**Vigil — Vision-grounded safety compliance copilot** · Python, FastAPI,
LangGraph, YOLO11s, pgvector, Docker
Turns construction-site images into audit-ready incident reports where every
claim cites a verified policy clause.

## Bullets

- Built an end-to-end vision + RAG service that converts site photos into
  policy-cited incident reports, combining a fine-tuned YOLO11s detector,
  relational PPE rules, hybrid retrieval, and a LangGraph assess/verify/repair
  loop (Python, FastAPI, PyTorch, LangGraph).
- Fine-tuned YOLO11s on 2,801 construction-site images, reaching **0.826 mAP50**
  overall and **0.903 helmet AP50 / 0.908 vest AP50**; shipped the weights with a
  class map so the runtime needs no code changes.
- Designed clause-aware hybrid retrieval (BM25 + dense embeddings, reciprocal
  rank fusion, lexical reranker), lifting **recall@1 from 0.81 to 0.86** and
  **MRR from 0.90 to 0.93** on a 21-query golden set.
- Enforced grounding in code rather than prompts: every citation must resolve to
  a retrieved clause and quote it verbatim, with one repair round; achieved
  **1.00 grounding, 1.00 citation accuracy, 0 fabricated citations** and zero
  severity-floor violations across the eval suite.
- Shipped a production-shaped service: API-key auth, upload limits,
  health/readiness probes, SQLAlchemy audit trail, Docker Compose with Postgres +
  pgvector, and a GHCR release workflow that builds, smoke-tests, and publishes
  the container. Both SQLite/memory and Postgres/pgvector profiles run in CI;
  **89 tests**, clean `ruff`/`mypy`.
- Built a responsive four-view safety-operations console served by FastAPI
  itself — a persistent sidebar, command menu (**Ctrl/Cmd K**), light/dark
  theme, and runtime status bar around a guided frame check, searchable incident
  log with persisted human review, policy library with hybrid-search inspection
  and ingestion, and a live System view. Tabler components are vendored so the
  page needs no CDN or JS build. The whole stack runs offline with a
  deterministic responder and hash embeddings, and switches to
  OpenAI/Anthropic + pgvector through environment variables.

## Tech keywords

Python · FastAPI · Pydantic · LangGraph · RAG · BM25 · reciprocal rank fusion ·
embeddings · pgvector · PostgreSQL · SQLAlchemy · YOLO11s · PyTorch · OpenCV ·
Docker · GitHub Actions · pytest · ruff · mypy

## Interview stories

**"The severity matrix outranked every specific clause."**
A clause that mentions every hazard won on body similarity for all four hazard
types, so reports cited the matrix instead of the specific rule. Fixed by
weighting clause-title coverage at 0.40 in the reranker, with a regression test.
Lesson: in regulatory text, titles are the curated signal.

**"The model cited clauses it was never given."**
Retrieval was correct, but the citation was invented with a plausible section
number. Prompting reduced it but could not bound it. Fixed with
`verify_grounding()`: clause id must be in the retrieved set, quote must be a
verbatim substring, one repair round, then citations are stripped and the report
is escalated to a human. Lesson: prompts are not a security boundary.

**"0.826 mAP50 is the least interesting number."**
Per-class AP and recall matter more. Helmet AP50 0.903 but recall 0.766 means the
failure mode is missed distant workers, not false alarms. That is why the
writeup says "validation split" and "640 px small-object recall" instead of
claiming production readiness.

## Numbers to remember

| Claim | Value |
|---|---|
| Detector mAP50 | 0.826 (validation) |
| Helmet / vest / person AP50 | 0.903 / 0.908 / 0.839 |
| Recall | 0.766 |
| Retrieval recall@1 | 0.86 with reranker (0.81 without) |
| MRR | 0.93 (0.90 without) |
| Grounding / citation accuracy | 1.00 / 1.00 |
| Severity-floor violations | 0 |
| Tests | 89 |
| Dataset | 2,801 images, 10 classes, CC BY 4.0 |

## What I would build next

1. Tracking (ByteTrack) and dwell-time rules, so one worker is one event, not one
   per frame.
2. Cross-encoder reranker measured against the lexical arm.
3. `interrupt()`-based durable human review.
4. Edge inference worker that posts `SafetyEvent`s, with the API kept stateless.
