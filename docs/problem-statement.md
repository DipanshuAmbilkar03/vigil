# Problem statement

## One line

Construction sites run 24/7 CCTV and review almost none of it, so safety
violations are found weeks late and the reports that do get written are
inconsistent and cite regulations from memory. ClearCite turns raw footage into
policy-cited incident drafts in seconds.

## Context

Sites already have cameras everywhere. The footage is passive: reviewed after an
incident, or spot-checked by a human who can watch a small fraction of it.
Compliance depends on periodic walkthroughs and paper checklists.

## Three compounding failures

1. **Coverage.** Manual sampling means most violations are never observed.
2. **Latency.** Review happens after the incident or after an audit notice, so
   corrective action arrives weeks late.
3. **Defensibility.** Reports vary by reviewer and cite regulations from memory.
   An uncited, unreproducible report is weak evidence in a dispute.

## Why the obvious solution fails

Point a general-purpose multimodal LLM at a frame and ask "is this a
violation?" It will answer. It will also invent a clause number, with high
confidence, in a plausible format. That is worse than no tool: the output looks
authoritative and cannot be checked without doing the manual work the tool was
supposed to remove.

Two distinct problems hide here:

* **Perception** — "helmet detected" is not "this person is missing a helmet".
  The second is relational, zone-aware and occlusion-sensitive.
* **Grounding** — retrieval alone does not stop a model from citing a clause it
  was not given.

## Approach

Separate the jobs so each can be verified:

| Stage | Output | Guarantee |
|---|---|---|
| Perception | structured hazard event with confidence | every claim traces to a detection and a zone polygon |
| Grounding | cited clause ids + verbatim quotes | verifier rejects anything not in the retrieved set |
| Decision | severity, actions, review routing | severity floors and review routing are code, not prompt |

## Success criteria

| Objective | Target |
|---|---|
| Hazard detection | mAP@50 ≥ 0.85 on a labelled PPE/zone set (requires PPE weights) |
| Policy retrieval | recall@5 ≥ 0.85 after reranking |
| Citation faithfulness | ≥ 90%, zero fabricated clause ids |
| Report latency | p95 < 3 s per event |
| Cost | < $0.02 per incident |
| Safety property | no ungrounded citation is ever presented as fact |

## Out of scope

Live multi-camera ingest at scale, identity recognition (excluded on privacy
grounds), training a detector from scratch, legal advice. ClearCite assists a human
reviewer; it does not replace sign-off.

## Current status

The reasoning path is complete and evaluated: recall@1 0.87, MRR 0.94, grounding
1.00, zero severity-floor violations across a 24-clause, five-hazard corpus. The
vision path runs end to end on real footage with a fine-tuned YOLO11s — mAP50
0.826 across all ten dataset classes, helmet AP50 0.903, mask AP50 0.924, vest
AP50 0.908 — trained on 2,801 construction-site images. The operations console
renders readable regulation cards with full clause text, document metadata,
verbatim quotes and rule checks, opens on the full policy library grouped by
document, and includes the frame queue, searchable audit log, human review, and
policy search/ingestion. Remaining work is tracking and production validation.

Known limits are tracked in `docs/architecture.md`: single-frame inference (no
tracking), one site's camera characteristics, and 640 px small-object recall.
