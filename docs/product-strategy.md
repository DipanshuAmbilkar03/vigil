# Product, flaws, and scale plan

This is the honest operator's view of ClearCite after the production v1 slice:
what it is useful for today, who pays for it, what is still broken, and how to
grow it without pretending a demo is an enterprise platform.

## 1. What it actually does today

```
photo (upload / drop / paste / phone camera)
  -> safe input: content validation, EXIF orientation, metadata stripping, pixel budget
  -> YOLO11s PPE detector (10 classes) + geometric rules (helmet / vest / mask / zones / plant proximity)
  -> SafetyEvent(s), one per person per hazard
  -> hybrid policy retrieval (BM25 + vector + lexical rerank)
  -> LLM assessment with strict citation contract
  -> verifier: unknown clause or non-verbatim quote is rejected / repaired / escalated
  -> deterministic severity floors + review routing
  -> console: readable cited findings with full clause cards, rule checks, incident log, full policy library, approvals/rejections, export
  -> policy chat composer pinned below the scrollable photo and report: grounded Q&A over indexed clauses with verified citation cards (server-side model proxy)
```

It is a **single-frame inspection and audit-evidence copilot**, not a live CCTV
monitoring system. That distinction matters for both the buyer and the roadmap.

## 2. Use case and users

### Current job to be done

A supervisor, safety officer, or consultant takes photos on a site walk and
needs a consistent, policy-cited finding record in minutes instead of writing
notes and reports from memory hours later.

Concrete current use cases:

- **Pre-audit / client-inspection prep:** photograph known risk areas, get
  PPE/zone findings with the exact clause quoted, fix before the auditor visits.
- **Daily supervisor walk:** batch of photos, ranked findings, one Markdown
  export for the site diary.
- **Subcontractor compliance evidence:** timestamped findings and human
  sign-off stored in the incident log.
- **Safety consultant deliverable:** consistent cited reports across many small
  clients without re-reading the manual each time.
- **Training / toolbox talks:** anonymised finding examples in format / on-demand.

### Who uses it vs who buys it

| Role | Relationship | What they need |
|---|---|---|
| Site supervisor / foreman | daily user | fast phone capture, obvious next action, no false alarms |
| HSE / EHS officer | daily user + champion | cited findings, review queue, exportable audit trail |
| HSE director / head of safety | economic buyer | fewer incidents, audit readiness, site-level risk visibility, ROI |
| General contractor | buyer / admin | subcontractor compliance across sites, policy enforcement, reporting |
| Independent safety consultant / auditor | buyer + user | multi-client workspaces, fast report drafts, defensible citations |
| Insurer / broker / claims | later buyer | risk evidence, loss-control reports (needs strong audit + data controls) |

**Best initial beachhead:** mid-sized construction contractors and independent
HSE consultants (roughly 20–500 workers, 1–20 active sites) that already take
site photos on phones/WhatsApp but have no structured evidence workflow. They
feel audit pain, can adopt in a week, and do not require enterprise security
review on day one.

**Not the first customer:** a large EPC or insurer with SSO, procurement, SOC 2,
on-prem, and 24/7 CCTV requirements. They will stall a small team for a year.

## 3. Flaws in the project

### Fixed in this hardening slice

| Flaw | Before | Now |
|---|---|---|
| Unvalidated image bytes | any bytes reached the decoder; extension/MIME trusted | content-validated JPEG/PNG/WebP, friendly 422 errors |
| Phone photos sideways | EXIF orientation ignored | orientation applied before detection |
| Metadata / decompression bombs | full body read, GPS/EXIF passed through, no pixel cap | streaming byte cap, pixel budget before decode, metadata stripped by re-encode |
| Silent low-quality input | tiny photos produce weak detections silently | non-blocking low-resolution warning returned and shown in the console |
| Vision model reloaded per request | `YOLO(model)` constructed on every `/analyze/image` | one lazy detector per process + serialised shared inference |
| Event loop blocked | CPU inference and agent ran inside `async` handler | image prep, inference, agent and persistence run in worker threads |
| LLM outage crashed request | provider exception returned 500 and lost the frame | per-event safe report: `grounded=false`, no citations, `needs_human_review=true`, severity floor preserved |
| Real-LLM wiring untested | OpenAI/Anthropic clients had no contract tests; no gateway support | protocol-level HTTP tests for both, configurable timeout + base URLs, explicit startup errors |
| Silent demo adapters in prod | `fake` LLM / `hash` embeddings looked like real config | `VIGIL_ENV=prod` logs explicit warnings |
| Photo input UX | picker + drag/drop only | multi-file queue, clipboard paste, mobile camera capture, client-side type/size rejection |

### Shipped in the readability + scope-expansion slice

| Flaw | Before | Now |
|---|---|---|
| Citations were bare IDs/quotes | no clause text, metadata or check trail in the UI | API returns full clause text, document title/owner/revision/status, section path, verified/quote-verified/applicable/synthetic flags, and five rule checks per report; console renders regulation cards |
| Policy library required searching | only search results were visible | `GET /policies` + default library view grouped by document with every clause, metadata, hazard tags, and a synthetic-corpus notice |
| Mask/proximity coverage incomplete | four hazards, three mapped classes, 21-clause corpus | five hazards (`ppe_missing_mask` added), ten-class label map, 24 clauses incl. `HCS-2.5` face/respiratory protection, mask/negative-evidence and cone/vehicle/machinery rules |
| Console looked generic | warm grey/green template UI | Graphite dark-by-default console with a quiet darker sidebar (wordmark, search, New image pill, policies and recent-check lists, profile/admin row with Add policies), a Graphite canvas with centered headline, photo action cards and pill composer, flat cards, monochrome controls, locally vendored fonts, readable regulation cards, a collapsible sidebar, Settings with Midnight Navy, Deep Pine, Warm Espresso and Black palettes, optional light theme, and a single-column workspace where the photo and a clickable report scroll above a bottom-pinned grounded policy-chat composer with verified citation cards |
| No follow-up Q&A on a finding | static report cards and policy search | grounded policy-chat composer pinned below the scrollable photo and report answers rules/regulation questions with the current photo as context, verified citation cards with expandable clause text, starter/follow-up prompts, rate limit, and a verified local fallback when the provider fails or a model reply fails citation checks; provider keys stay server-side behind same-origin `POST /chat`, with `VIGIL_CHAT_VISITOR_MODEL` gating visitor model access |
| Retraining script mapped 3 classes | 10-class weights were partially ignored | Kaggle notebook alias table maps all ten classes; existing weights already contain them, so no retrain is required to use the new scope |

### Still missing (product / UX)

- **Normal accounts and per-user private workspaces** exist (email/password with
  salted scrypt hashes, owner-scoped reports/reviews/stats, ephemeral chat), but
  there are no **organisations, roles, or named administrator accounts**: all
  administrators share one password and the deployment-wide view. No SSO,
  per-site access control, or organization-level tenancy yet.
- **Zones and cameras cannot be configured from the console.** Zones only arrive
  as a JSON form field on the API; a normal supervisor cannot draw a restricted
  area or name a camera.
- **No deductions/tracking across photos.** The same missing helmet in ten
  photos becomes ten separate findings instead of one resolved incident.
- **Single shared policy library.** Every customer must use the bundled HCS
  policies; no per-tenant policies, versioning, effective dates, or regional
  rule packs. PDF ingestion is page-level, not clause-level.
- **No notifications or integrations** (email, Slack/Teams/WhatsApp, Procore,
  Autodesk, SafetyCulture, webhooks). Export is Markdown/JSON only.
- **Weak mobile/offline story.** It is a responsive web console, not an
  installable PWA; no offline queue for poor site signal.
- **No reviewer feedback loop.** Approvals/rejections are stored but never used
  to measure precision, tune thresholds, or propose corrections.
- **No site/context metadata on upload** (site, shift, camera, task) beyond
  filename; the report cannot be filtered per customer site yet.

### Still missing (perception / ML)

- Trained on one dataset's sites, cameras and lighting. mAP50 0.826 overall,
  helmet 0.903; **small/distant workers are the main miss** at 640 px.
- **Crowding/occlusion** can attach one person's helmet or vest box to another
  person; geometry has no identity exclusivity.
- **No temporal reasoning:** no tracking, dwell time, speed, near-miss, or “took
  helmet off for 5 seconds” vs “never wore one”.
- Coverage is narrow: helmet, face covering, hi-vis vest, restricted zone,
  pedestrian/moving plant proximity only. No harness/lanyard, gloves, eye
  protection, ladder/edge work, machine guarding, housekeeping, permit-to-work,
  or manual-handling hazards. The 10-class detector maps cone/vehicle/machinery
  and explicit negatives, but the policy corpus only cites the five modelled
  hazards.
- Proximity is a crude normalised centre distance, not calibrated 3D distance or
  trajectory prediction, and image-space polygons are sensitive to camera
  motion.
- No confidence calibration per site/camera and no systematic false-positive /
  false-negative measurement on customer footage.

### Still missing (engineering / operations)

- **SQLite + in-process vector store + single process** on the default and Modal
  deployment. No migrations (schema via `create_all`), no multi-worker API, no
  HA, no PITR/backup runbook.
- **RLS/queue/backpressure absent:** photo analysis runs inline; a photo with
  many events makes many sequential LLM calls. No job queue, retries at the
  request level, caching/idempotency, token or cost budgets, or GPU batching.
- **Rate limiting is in-process memory** per worker, keyed on spoofable
  `X-Forwarded-For`; no Redis/distributed limiter.
- **Observability is thin:** no structured logs with request IDs, metrics,
  traces, Sentry, cost dashboards, or alerts. `/health` and `/ready` are basic.
- **Audit completeness:** reports store model name but not prompt version, policy
  corpus version, image hash, or detector version. Images are not retained (a
  privacy win) but there is no optional evidence-photo retention for disputes.
- **Security/compliance:** no CSRF token beyond SameSite+origin checks, no
  secrets rotation workflow, no customer data deletion/export endpoint, no DPIA,
  SOC 2, ISO 27001, or penetration test. CSP still allows `'unsafe-inline'`.
- **Test gaps:** strong unit/API suite (201 tests) and contract tests for image
  input and LLM providers, but no automated browser E2E, load/soak test,
  side-by-side provider eval in CI, or fuzzing on uploads. Frontend coverage is
  mostly static assertions.

### Business-model risks

- **Crowded category:** SafetyCulture/iAuditor (workflow), Intenseye/viAct/etc.
  (computer vision CCTV). “AI safety copilot” is not a wedge by itself.
- **Liability asymmetry:** a missed hazard can create legal exposure; a false
  alarm destroys supervisor trust. The product must stay positioned as
  decision support with human sign-off and clear measurement, not autonomous
  enforcement.
- **Worker privacy:** photos contain faces. No biometric identification exists
  today, but EU works-council consultation, GDPR/DPIA, retention limits, and
  clear no-face-recognition commitments are mandatory before EU sales.
- **Weak initial moat:** the model and prompts are replicable. The defensible
  assets are site-specific policy libraries with verified clause citations,
  review outcomes (hard negatives), audit history, and workflow integrations.

## 4. Business and scaling plan

### Business model (practical options)

1. **Per-site SaaS** (primary): e.g. Starter $149–299/site/month (1–2 users,
   several hundred photos/month, shared policy pack, export); Team $499–999/
   site/month (multi-user, custom policies, zones/cameras, integrations, SSO).
2. **Consultant / auditor plan:** per-client workspaces, white-label PDF/Markdown
   deliverables, bulk photo batches. High-fit early customer, short sales cycle.
3. **Usage overage:** bundles of analysed photos or video minutes for
   vision/LLM cost; keep base fee high enough to cover support/CAC.
4. **Onboarding services:** policy digitisation, zone/camera setup, review
   workflow configuration — $500–2,500 one-time; useful cash and forces policy
   quality early.
5. **Enterprise/on-prem or VPC:** annual contract with SSO/SCIM, custom policy
   packs, retention/DPA, SLA, support; do not offer until Phase 2 capabilities
   exist.
6. **Later:** insurer/broker loss-control reports and API access; only after
   audit-grade evidence and data controls.

### Go-to-market

- Recruit **5–10 design partners** (contractors + independent consultants) via
  warm network, local safety associations, and LinkedIn safety communities.
- Sell a **4–6 week paid pilot** on one site with a narrow success metric:
  hours saved per inspection, findings reviewed per week, audit-prep time,
  grounded citations, precision on reviewed high-severity findings.
- Instrument metrics from day one: time-to-report, % photos with findings,
  % findings reviewed, false-positive rate on reviewed items, weekly active
  sites, photos/site/week, inference + LLM cost per analysed photo, gross margin.
- Channel: safety consultants are both users and distribution; give them a
  multi-client plan and referral revenue share.
- Expand from “photo-to-report” into “inspection workflow” only where customers
  pull: scheduling, corrective-action tracking, notifications, integrations.

### Scaling architecture by stage

**Stage 0 — pilot (current code, 1 site → ~10 sites):**
one FastAPI process, Postgres + pgvector, CPU YOLO, in-process queue, single
admin. Keep one writer per DB. Good enough to validate usefulness and measure
precision/cost; do not promise 24/7 CCTV.

**Stage 1 — production v1 (multi-customer, photos):**
- Postgres + pgvector, Alembic migrations, connection pooling, backups/PITR.
- Object storage (S3/R2) with presigned uploads; optional evidence retention
  policy and deletion endpoint; images still processed in memory by default.
- Background worker queue (Redis + arq/Dramatiq/Celery or SQS) for image
  analysis + LLM calls; API creates a job, returns status/webhook; frontend polls
  or streams progress; idempotency keys.
- Organisations/users/roles with OIDC SSO; per-org sites, cameras, zone maps,
  policy libraries and policy versions.
- Redis rate limiter, request IDs, structured logging, OpenTelemetry/Sentry,
  cost/token metrics per org, LLM response cache for identical events,
  circuit breaker + fallback model.
- Separate CPU/GPU inference workers (ONNX Runtime/OpenVINO/Triton) with
  concurrency limits; pre-signed direct upload; image downscaling before model.
- CI gates: lint/format/types/unit/contract + eval golden set threshold +
  container smoke + browser E2E.

**Stage 2 — video / CCTV scale:**
- RTSP/WebRTC ingestion gateway, site edge boxes or cloud GPU workers, frame
  sampling and motion/PPE-triggered keyframes, ByteTrack tracking with
  dwell-time/cooldown events so one violation = one incident, not per frame.
- Event streaming (Kafka/Kinesis/SQS) between perception and reasoning;
  autoscaled inference pools; clips/evidence in object storage; camera/zone
  calibration per site; per-camera health monitoring.
- Multi-region deployment/data residency, organization-level tenancy isolation
  on top of the existing per-user accounts, enterprise identity (SCIM), audit
  exports, SOC 2/ISO 27001 program, pen test, DPA/DPIA.

**Stage 3 — platform moat:**
- Per-tenant/regional policy packs with clause-level versioning and change
  impact analysis; customer-specific fine-tuning/hard-negative loop from
  reviewer decisions; risk dashboards and benchmarking across sites; workflow
  integrations; mobile offline PWA; insurer/auditor reporting APIs.

### Unit economics guardrails

- Budget **< $0.01–0.02 per incident** in LLM cost: use the fast model for
  routine assessment, cache retrievals, batch events, cap retries/repair rounds,
  log token usage per report.
- Track CPU inference milliseconds per photo and images analysed per $ of
  compute; batch/quantize/edge-offload before margins compress.
- Price per site so gross margin stays > 75–80% after inference + storage +
  support; usage overages protect against heavy photo/video users.

## 5. Spec + test-driven delivery process

The contract for this slice is in `docs/specs/production-readiness.md`. The
process to keep the project production-shaped:

1. Write or update the requirement ID and acceptance criteria in `docs/specs/`.
2. Add/adjust failing tests that name the requirement ID (`IMG-*`, `LLM-*`,
   `API-*`, `OPS-*`).
3. Implement the smallest change that makes them pass; no separate behaviour
   without a spec/test.
4. Run local gates: `uv run pytest`, `uv run ruff check .`,
   `uv run ruff format --check .`, `uv run mypy`.
5. For provider/infra adapters, add protocol-level contract tests against local
   stub servers (as done for OpenAI and Anthropic) instead of mocking internals.
6. Keep golden-set evaluation in CI once a real LLM backend is enabled, and add
   browser E2E + load tests before the first paid multi-user deployment.

### Next engineering steps, in order of value

1. **Organizations, roles, and org/site/camera/zone/policy data model** (builds
   on the existing per-user accounts and unblocks real customers and the zone
   feature).
2. **Async job queue + object storage + Postgres migrations + eval gate**
   (removes single-process limits; makes latency/cost measurable).
3. **Policy versioning per tenant + clause-level PDF ingestion** (the actual
   compliance moat).
4. **Tracking/deduplication + short video clip ingest** (fixes duplicate events
   and matches the “footage” promise without building full 24/7 CCTV yet).
5. **Reviewer analytics feedback loop + site risk dashboard + notifications**
   (turns reports into a workflow customers pay to keep using).
6. **Edge/ONNX inference, cost controls, observability, SOC 2/DPIA readiness**
   before enterprise or insurer deals.
