---
title: Vigil
emoji: 🦺
colorFrom: indigo
colorTo: gray
sdk: docker
app_port: 8000
pinned: false
license: mit
short_description: Vision-grounded safety incident review demo
---

# Vigil — live demo

Vigil turns a construction-site photo into a reviewable incident draft:

1. A fine-tuned **YOLO11s** detector finds people, helmets, and vests.
2. Geometry rules turn the boxes into hazards (missing head protection, missing
   high-visibility vest, restricted-zone entry, pedestrian/plant proximity).
3. Hybrid retrieval finds the relevant policy clauses.
4. A verifier checks every citation ID and quote before the report is shown.
5. A human can approve, reject, or escalate the finding.

## Demo notes

- **Single-frame images only.** There is no video tracking in this build.
- **Synthetic policy corpus.** The bundled `HCS-*` / `TMP-*` documents are written
  for the demo, not real regulations. “Policy verified” means the quote exists
  verbatim in the ingested corpus. Ingest your own controlled documents for real
  use.
- **Offline deterministic responder.** The hosted demo runs without an LLM API
  key, so the report prose comes from a deterministic policy responder. The
  detector, retrieval, citation checks, severity floors, database, and review
  workflow are real.
- **Demo data resets.** The Space uses ephemeral SQLite storage, so incidents and
  reviews disappear when the Space restarts or rebuilds.
- **No authentication.** This public demo leaves write endpoints open so visitors
  can try the sample photo. Do not upload confidential images.

[Source code](https://github.com/DipanshuAmbilkar03/vigil) ·
[Model card](https://github.com/DipanshuAmbilkar03/vigil/blob/main/docs/model-card.md) ·
[Architecture](https://github.com/DipanshuAmbilkar03/vigil/blob/main/docs/architecture.md)
