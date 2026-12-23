# Resume material

Copy the bullets, keep the numbers, and be ready to defend each one.

## Resume entry

**ClearCite — Vision-Grounded Safety Compliance Copilot**
AI/ML Engineer — Solo Project · Dec 2026 – Present
[Live demo](https://dipanshuambilkar03--vigil-web.us-east.modal.run/app/) ·
[Source](https://github.com/DipanshuAmbilkar03/vigil)

Turns construction-site images into policy-cited incident drafts where every
claim cites a verified policy clause. Fine-tuned YOLO11s detector, hybrid
retrieval over the policy corpus, citation verification, and a human-in-the-loop
review queue, deployed as a public scale-to-zero FastAPI service.

**Tech:** Python, FastAPI, PyTorch, YOLO11s, LangGraph, pgvector, SQLAlchemy,
Docker, Modal, GitHub Actions

## Bullets

- Built an end-to-end vision + RAG service that converts site photos into
  policy-cited incident reports, combining a fine-tuned YOLO11s detector,
  relational PPE rules, hybrid retrieval, and a LangGraph assess/verify/repair
  loop (Python, FastAPI, PyTorch, LangGraph).
- Fine-tuned YOLO11s on 2,801 construction-site images across 10 classes,
  reaching **0.826 mAP50** overall and **0.903 helmet / 0.924 mask / 0.908 vest
  AP50**; shipped a 10-class label map so the runtime uses explicit negative,
  cone, machinery and vehicle detections with no code changes.
- Designed clause-aware hybrid retrieval (BM25 + dense embeddings, reciprocal
  rank fusion, lexical reranker), lifting **recall@1 from 0.83 to 0.87** and
  **MRR from 0.91 to 0.94** on a 23-query golden set.
- Enforced grounding in code rather than prompts: every citation must resolve to
  a retrieved clause and quote it verbatim, with one repair round; achieved
  **1.00 grounding, 1.00 citation accuracy, 0 fabricated citations** and zero
  severity-floor violations across the eval suite.
- Shipped a production-shaped service: API-key/auth session gating, upload
  limits, health/readiness probes, SQLAlchemy audit trail, Docker Compose with
  Postgres + pgvector, and a GHCR release workflow that builds, smoke-tests, and
  publishes the container. Both SQLite/memory and Postgres/pgvector profiles run
  in CI; **201 tests**, clean `ruff`/`mypy`.
- Built an end-to-end grounded policy chat: a composer pinned below the
  scrollable photo report answers rules/regulation questions with the active
  photo's findings as context and renders verified clause citation cards. Model replies are validated against
  retrieved clauses and quotes, with a deterministic local fallback on unknown
  citations or provider failure; the browser only calls a rate-limited
  same-origin `/chat` endpoint so provider API keys stay server-side, with
  `VIGIL_CHAT_VISITOR_MODEL` gating visitor access to the model.
- Built a responsive three-view safety-operations console served by FastAPI
  itself — a responsive Graphite dark-by-default design with a quiet darker
  sidebar (wordmark, search, New image pill, policy and recent-check
  lists, profile row), a centered home headline with a pill composer,
  selectable Midnight Navy, Deep Pine, Warm Espresso and Black palettes in
  Settings, collapsible desktop sidebar and mobile drawer, locally vendored
  fonts, and an optional light theme around a frame check, searchable incident
  log with persisted human review, and a default policy library with full
  clause cards grouped by document. Citations render full clause text,
  owner/revision metadata, verbatim quotes, verification badges and five rule
  checks; the bundled corpus is clearly marked synthetic. The whole stack runs
  offline with a deterministic responder and hash embeddings, and switches to
  OpenAI/Anthropic + pgvector through environment variables.
- Deployed the demo publicly on Modal's free Starter credits: a scale-to-zero,
  single-container ASGI app with a persistent Volume for SQLite and the policy
  index. Verified the full loop on the public URL — 7 detections → 4 grounded
  reports → review — and confirmed reports and reviews reload unchanged after a
  forced container stop.

## Live demo

<https://dipanshuambilkar03--vigil-web.us-east.modal.run/app/>

The free deployment intentionally leaves provider keys unset, so report prose
comes from the deterministic responder. Detection, retrieval, citation
verification, severity rules, and review are the real pipeline.

## Tech keywords

Python · FastAPI · Pydantic · LangGraph · RAG · BM25 · reciprocal rank fusion ·
embeddings · pgvector · PostgreSQL · SQLAlchemy · YOLO11s · PyTorch · OpenCV ·
Docker · Modal · GitHub Actions · pytest · ruff · mypy

## Interview stories

**"The severity matrix outranked every specific clause."**
A clause that mentions every hazard won on body similarity for every hazard
type, so reports cited the matrix instead of the specific rule. Fixed by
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
| Retrieval recall@1 | 0.87 with reranker (0.83 without) |
| MRR | 0.94 (0.91 without) |
| Grounding / citation accuracy | 1.00 / 1.00 |
| Severity-floor violations | 0 |
| Tests | 201 |
| Policy corpus | 24 clauses, 5 hazards, synthetic demo corpus |
| Dataset | 2,801 images, 10 classes, CC BY 4.0 |

## What I would build next

1. Tracking (ByteTrack) and dwell-time rules, so one worker is one event, not one
   per frame.
2. Cross-encoder reranker measured against the lexical arm.
3. `interrupt()`-based durable human review.
4. Edge inference worker that posts `SafetyEvent`s, with the API kept stateless.
