# 60-second walkthrough

A single take is enough. The goal is not to tour every file — it is to show one
frame becoming a cited report, and to make the verification claim credible.

## Before recording

```bash
uv sync --extra dev --extra vision
uv run vigil ingest data/policies --replace

export VIGIL_YOLO_MODEL=models/vigil-ppe-yolo11s.pt
export VIGIL_YOLO_LABEL_MAP=models/label_map.json
uv run vigil serve
```

Open two tabs and leave them warm:

- `http://localhost:8000/demo/?sample=1` — the sample runs on load, so the first
  frame of the recording is already populated.
- `http://localhost:8000/docs` — optional, only if you want to mention the API.

Record at 1440×900 or larger. Hide the browser bookmarks bar; close anything with
keys or personal data. The default responder is offline and labelled
`offline policy responder` — that is intentional, not a missing step.

## Shot list

| Time | On screen | Say |
|---|---|---|
| 0:00–0:07 | Title / README top | "Sites record thousands of hours of CCTV and review almost none of it. Violations are found weeks late, and the reports cite regulations from memory." |
| 0:07–0:15 | Architecture diagram | "Vigil turns one frame into a cited incident report. It is not a chatbot over images: perception produces structured facts, then the policy layer grounds every claim." |
| 0:15–0:27 | `/demo/?sample=1`, hover the boxes | "YOLO11s finds seven boxes — two workers, a helmet, and the negative PPE classes it was trained on. Missing gear is decided relationally: does a helmet box actually overlap this person's head?" |
| 0:27–0:40 | Scroll the report cards | "Three reports. The worker on the ladder without a helmet is high severity. Both vest violations are medium. Each one cites the clause it rests on: HCS-2.2 and HCS-2.3." |
| 0:40–0:50 | Expand "Why this severity", point at `grounded` | "Citations are verified in code, not by prompt. The clause id must be in the retrieved set and the quote must appear verbatim. If either check fails, the citation is stripped and the report goes to human review." |
| 0:50–0:57 | Terminal: `uv run pytest -q`, then `uv run python evals/run_evals.py` | "Eighty-seven tests. Retrieval recall@1 0.86 with the reranker, grounding 1.00, zero severity-floor violations." |
| 0:57–1:00 | Back to the demo | "Next is tracking, so one worker missing a helmet is one event, not one per frame." |

## Numbers to keep straight

| Claim | Value | Where it comes from |
|---|---|---|
| Detector mAP50 | 0.826 | `models/vigil_metrics.json` (validation split) |
| Helmet AP50 | 0.903 | same |
| Person AP50 | 0.839 | same |
| Retrieval recall@1 | 0.86 | `evals/` with the lexical reranker |
| Grounding rate | 1.00 | `evals/` |
| Tests | 87 | `uv run pytest -q` |

## Do not say

- "Real-time" — this is single-frame; tracking is next.
- "Production-ready" — the pgvector path is written but not load-tested here.
- "0.826 on held-out test data" — it is the validation split, which also selected
  the checkpoint. Say "validation split" and the caveat is already covered.
