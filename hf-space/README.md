---
title: ClearCite
emoji: 🦺
colorFrom: gray
colorTo: blue
sdk: docker
app_port: 7860
pinned: false
---

# ClearCite (Vigil)

Vision-grounded safety compliance copilot. Upload a site photo → YOLO PPE
detection → hybrid policy retrieval → verified citations → incident report
with human review. Chat is grounded in the indexed policy corpus.

Live demo of the same codebase. Note: the Space filesystem is ephemeral —
the SQLite database and vector store reset when the Space restarts, and
accounts/reports must be recreated after a restart. Secrets (admin
password, session secret, Google OAuth, Muse keys) are configured as
Space secrets by the owner.
