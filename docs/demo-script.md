# 60-second walkthrough

A single take is enough. The goal is not to tour every file — it is to show one
frame becoming a cited report, then show that the report is reviewable and the
policy basis is inspectable.

## Before recording

```bash
uv sync --extra dev --extra vision
uv run vigil ingest data/policies --replace

export VIGIL_YOLO_MODEL=models/vigil-ppe-yolo11s.pt
export VIGIL_YOLO_LABEL_MAP=models/label_map.json
uv run vigil serve
```

Open two tabs and leave them warm:

- `http://localhost:8000/app/?sample=1` — the sample runs on load, so the first
  frame of the recording is already populated. Add the second frame during the
  take to show queueing.
- `http://localhost:8000/docs` — optional, only if you want to mention the API.

Record at 1440×900 or larger. Hide the browser bookmarks bar; close anything with
keys or personal data. The console has a light/dark toggle in the sidebar and
keeps backend details out of the review workflow. The default responder stays
offline — that is intentional, not a missing step.

## Shot list

| Time | On screen | Say |
|---|---|---|
| 0:00–0:07 | Title / README top | "Sites record thousands of hours of CCTV and review almost none of it. Violations are found weeks late, and the reports cite regulations from memory." |
| 0:07–0:15 | Architecture diagram | "Vigil turns one frame into a cited incident report. It is not a chatbot over images: perception produces structured facts, then the policy layer grounds every claim." |
| 0:15–0:25 | `/app/?sample=1`, hover the boxes | "YOLO11s finds the workers and the PPE classes it was trained on. Missing gear is decided relationally: does a helmet box actually overlap this person's head? The photo queue accepts more frames without blocking the page." |
| 0:25–0:37 | Scroll the findings, open one "Evidence & next steps" | "Three findings, ranked by severity. The worker on the ladder without a helmet is high; both vest violations are medium. The card stays short. Open it and the required actions and the verbatim clause are right there: HCS-2.2 and HCS-2.3." |
| 0:37–0:47 | Click "Open incident", show filters, open a report | "Every finding is persisted with its evidence. The log filters by severity, hazard, or review state. Review is one level: approve or reject closes the finding; escalate hands it to a higher-level reviewer. Only escalations stay in the queue." |
| 0:47–0:54 | Policy library: search, toggle match scores, add documents | "The same retrieval layer is inspectable directly: toggle the BM25 and vector scores, read the clause text, and see the corpus. New policies can be ingested without a redeploy." |
| 0:54–1:00 | Back to Frame check, then terminal `uv run pytest -q` | "Ninety tests, with retrieval recall@1 0.86 with the reranker, grounding 1.00, and zero severity-floor violations. Next is tracking, so one worker missing a helmet is one event, not one per frame." |

## Numbers to keep straight

| Claim | Value | Where it comes from |
|---|---|---|
| Detector mAP50 | 0.826 | `models/vigil_metrics.json` (validation split) |
| Helmet AP50 | 0.903 | same |
| Person AP50 | 0.839 | same |
| Retrieval recall@1 | 0.86 | `evals/` with the lexical reranker |
| Grounding rate | 1.00 | `evals/` |
| Tests | 90 | `uv run pytest -q` |

## Do not say

- "Real-time" — this is single-frame; tracking is next.
- "Production-ready" — the pgvector path is written but not load-tested here.
- "0.826 on held-out test data" — it is the validation split, which also selected
  the checkpoint. Say "validation split" and the caveat is already covered.
