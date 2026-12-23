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
  frame of the recording is already populated in the single-column workspace:
  photo first, clickable report below it, and a chat composer pinned to the
  bottom while the photo and report scroll above it.
  `/app/` without `?sample=1` opens the home canvas: centered headline, pill
  composer, policy and recent-check lists in the Graphite sidebar. Add the
  second frame during the take to show queueing.
- `http://localhost:8000/docs` — optional, only if you want to mention the API.

Record at 1440×900 or larger. Hide the browser bookmarks bar; close anything with
keys or personal data. The console opens in the Graphite dark theme and has a
light/dark toggle plus a Settings dialog with Graphite, Midnight Navy, Deep
Pine, Warm Espresso, and Black palettes; it keeps backend details out of the
review workflow. The default responder stays offline — that is intentional, not
a missing step.

## Shot list

| Time | On screen | Say |
|---|---|---|
| 0:00–0:06 | Title / README top | "Sites record thousands of hours of CCTV and review almost none of it. Violations are found weeks late, and the reports cite regulations from memory." |
| 0:06–0:13 | Architecture diagram | "ClearCite turns one frame into a cited incident report. It is not a chatbot over images: perception produces structured facts, then the policy layer grounds every claim." |
| 0:13–0:23 | `/app/?sample=1`, hover the boxes | "YOLO11s finds the workers and the PPE classes it was trained on. Missing gear is decided relationally: does a helmet box actually overlap this person's head? The photo queue accepts more frames without blocking the page." |
| 0:23–0:34 | Click the "Report" row to reveal the findings, open one "Evidence & next steps" | "Four findings, ranked by severity. The worker without head protection is high; two missing hi-vis vests and one missing face covering are medium. The photo and report scroll above the pinned composer. Clicking the report row opens the required actions, rule checks, full clause text and verbatim quote — HCS-2.2, HCS-2.3 and HCS-2.5." |
| 0:34–0:44 | Pinned chat composer: ask "What is happening in this photo?", then "What should I do first?" and "What about the face covering?" | "The composer stays at the bottom while the photo and report scroll above it, and answers open in a panel just above the input. It can answer photo questions from the active frame and rules questions from the indexed policy with verified clause cards you can expand. Unknown clauses are refused, and the model key stays on the server — the browser only calls the same-origin chat endpoint." |
| 0:44–0:52 | Click "Open incident", show filters, open a report | "Every finding is persisted with its evidence. The log filters by severity, hazard, or review state. Review is one level: approve or reject closes the finding; escalate hands it to a higher-level reviewer. Only escalations stay in the queue." |
| 0:52–0:58 | Policy library: full library, search, toggle match scores, open Add policies | "Policies in the sidebar jump straight to a document; the policy library opens on every clause grouped by document, with owner, revision, full text, hazard tags and a synthetic-corpus notice. Search the same retrieval layer and toggle BM25 and vector scores; signed-in admins add policies from the admin dialog or the library header, and new clauses become citable without a redeploy." |
| 0:58–1:00 | Back to Frame check, then terminal `uv run pytest -q` | "201 tests, with retrieval recall@1 0.87 with the reranker, grounding 1.00, and zero severity-floor violations. Next is tracking, so one worker missing a helmet is one event, not one per frame." |

## Numbers to keep straight

| Claim | Value | Where it comes from |
|---|---|---|
| Detector mAP50 | 0.826 | `models/vigil_metrics.json` (validation split) |
| Helmet / mask / vest AP50 | 0.903 / 0.924 / 0.908 | same |
| Person AP50 | 0.839 | same |
| Retrieval recall@1 | 0.87 | `evals/` with the lexical reranker |
| Grounding rate | 1.00 | `evals/` |
| Tests | 201 | `uv run pytest -q` |

## Do not say

- "Real-time" — this is single-frame; tracking is next.
- "Production-ready" — the pgvector path is written but not load-tested here.
- "0.826 on held-out test data" — it is the validation split, which also selected
  the checkpoint. Say "validation split" and the caveat is already covered.
- "The model runs in the browser" or "bring your own API key" — chat goes through
  the server-side proxy and provider keys are never exposed to the page.
