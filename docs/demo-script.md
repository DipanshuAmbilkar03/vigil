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
  take to show queueing. The **System** view shows the live storage paths
  if you want to mention where the audit trail lives.
- `http://localhost:8000/docs` — optional, only if you want to mention the API.

Record at 1440×900 or larger. Hide the browser bookmarks bar; close anything with
keys or personal data. The console has a command menu (**Ctrl/Cmd K**), a
light/dark toggle, and a status bar showing the active backends. The default
responder is offline and labelled `offline policy responder` — that is
intentional, not a missing step.

## Shot list

| Time | On screen | Say |
|---|---|---|
| 0:00–0:07 | Title / README top | "Sites record thousands of hours of CCTV and review almost none of it. Violations are found weeks late, and the reports cite regulations from memory." |
| 0:07–0:15 | Architecture diagram | "Vigil turns one frame into a cited incident report. It is not a chatbot over images: perception produces structured facts, then the policy layer grounds every claim." |
| 0:15–0:25 | `/app/?sample=1`, hover the boxes | "YOLO11s finds seven boxes — two workers, a helmet, and the negative PPE classes it was trained on. Missing gear is decided relationally: does a helmet box actually overlap this person's head? The frame queue accepts more frames without blocking the page." |
| 0:25–0:37 | Scroll the report cards | "Three reports. The worker on the ladder without a helmet is high severity. Both vest violations are medium. Each one cites the clause it rests on: HCS-2.2 and HCS-2.3." |
| 0:37–0:47 | Click "Open in incident log", show filters and stats, then open a report | "Every report is persisted with its evidence. The log filters by severity, hazard, or review state, and a reviewer can approve, reject, or escalate with a note. Only escalations stay in the queue." |
| 0:47–0:54 | Policy library: search, toggle retrieval details, ingest form | "The same retrieval layer is inspectable directly: toggle the BM25 and vector scores, read the clause text, and see the corpus. New policies can be ingested without a redeploy." |
| 0:54–1:00 | Back to Analyze, then terminal `uv run pytest -q` | "Eighty-nine tests, with retrieval recall@1 0.86 with the reranker, grounding 1.00, and zero severity-floor violations. Next is tracking, so one worker missing a helmet is one event, not one per frame." |

## Numbers to keep straight

| Claim | Value | Where it comes from |
|---|---|---|
| Detector mAP50 | 0.826 | `models/vigil_metrics.json` (validation split) |
| Helmet AP50 | 0.903 | same |
| Person AP50 | 0.839 | same |
| Retrieval recall@1 | 0.86 | `evals/` with the lexical reranker |
| Grounding rate | 1.00 | `evals/` |
| Tests | 89 | `uv run pytest -q` |

## Do not say

- "Real-time" — this is single-frame; tracking is next.
- "Production-ready" — the pgvector path is written but not load-tested here.
- "0.826 on held-out test data" — it is the validation split, which also selected
  the checkpoint. Say "validation split" and the caveat is already covered.
