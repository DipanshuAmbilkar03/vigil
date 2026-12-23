# Production readiness spec (v1 slice)

Status: **implemented in this repo** unless marked *Roadmap*. This spec is the
contract for the production hardening slice. Requirement IDs are referenced by
the tests that enforce them.

## Scope

This slice turns the local demo into a deployable single-service product:

- safe, forgiving photo input
- real-LLM configuration (OpenAI, Anthropic, or an OpenAI-compatible gateway)
- degraded-mode safety when an LLM fails
- non-blocking request handling
- explicit production configuration warnings

Email/password accounts with per-user private workspaces are included.
Organizations, roles/SSO, named administrator accounts, video/tracking,
background queues, and object storage are out of scope for v1 and listed in
the roadmap in `docs/product-strategy.md`.

## Requirements

### Image input

| ID | Requirement | Acceptance criteria | Tests |
|---|---|---|---|
| `IMG-1` | Validate uploads by decoded content, not filename or MIME header. | JPEG, PNG and WebP decode; corrupt or other formats return `422` with an actionable message and never reach the detector. | `tests/test_image_input.py`, `tests/test_api.py::test_image_rejects_non_image_bytes` |
| `IMG-2` | Normalise phone photos before inference. | EXIF orientation is applied; dimensions reported in the response match the oriented image; metadata is stripped by re-encoding. | `tests/test_image_input.py::test_exif_orientation_is_applied`, `::test_metadata_is_stripped` |
| `IMG-3` | Protect memory from decompression bombs. | Images above `VIGIL_MAX_IMAGE_PIXELS` are rejected with `422` before full decode. | `tests/test_image_input.py::test_pixel_limit_is_enforced`, `tests/test_api.py::test_image_pixel_limit_is_enforced` |
| `IMG-4` | Never read an unbounded upload body. | The route reads at most `limit + 1` bytes; larger files return `413` mentioning the limit. | `tests/test_deploy.py::test_upload_limit_applies_before_vision` |
| `IMG-5` | Warn on low-resolution inputs without blocking them. | Responses include `image.warnings` when a side is below `VIGIL_MIN_IMAGE_SIDE`; console displays the warning next to the frame. | `tests/test_image_input.py::test_low_resolution_warns`, `tests/test_api.py::test_image_response_reports_quality_metadata` |
| `IMG-6` | Make photo capture easy on desktop and mobile. | Console accepts multi-file drop/pick, clipboard paste, and mobile camera capture; client rejects wrong type or > upload limit before sending. | `tests/test_demo.py::test_app_supports_paste_and_camera_capture` |

### LLM provider

| ID | Requirement | Acceptance criteria | Tests |
|---|---|---|---|
| `LLM-1` | Provider selection is configuration only. | `fake`, `openai`, `anthropic`; missing credentials fail at startup with an explicit error; existing key-less local path still works. | `tests/test_llm_providers.py::test_build_llm_fails_loudly_without_credentials` |
| `LLM-2` | Support real OpenAI-compatible endpoints and configurable timeouts. | `VIGIL_OPENAI_BASE_URL` and `VIGIL_ANTHROPIC_BASE_URL` are passed to SDK clients; `VIGIL_LLM_TIMEOUT_SECONDS` applies to both. Verified against local HTTP servers implementing each provider protocol. | `tests/test_llm_providers.py::test_openai_client_speaks_chat_completions`, `::test_anthropic_client_speaks_messages` |
| `LLM-3` | Provider outage or malformed output must never crash a request or invent citations. | `ComplianceAgent.analyze` returns a report with `grounded=false`, `citations=[]`, `needs_human_review=true`, severity floor applied, and an explanatory rationale; other events in the same frame still produce reports. | `tests/test_agent.py::test_provider_failure_returns_safe_review_report`, `::test_malformed_model_output_returns_safe_review_report`, `tests/test_api.py::test_llm_outage_degrades_to_review_queue` |
| `LLM-4` | Production configuration cannot silently run demo adapters. | `VIGIL_ENV=prod` with `fake` LLM or `hash` embeddings logs an explicit warning at startup. | `tests/test_deploy.py::test_prod_warns_when_using_offline_adapters` |

### Serving and operations

| ID | Requirement | Acceptance criteria | Tests |
|---|---|---|---|
| `API-1` | CPU-bound photo analysis does not block the event loop. | Image normalisation, vision inference and agent calls run in worker threads; `/health` answers while a slow analysis is in flight. | `tests/test_api.py::test_health_stays_responsive_during_analysis` |
| `API-2` | Analysis persists only for signed-in principals. | Anonymous `/analyze/image` returns a preview without persisting; normal accounts save owner-scoped findings, administrators save deployment-owned findings, and stored reads (`/reports`, `/reports/{id}`, `/stats`) require sign-in per `STORE-3`. | `tests/test_deploy.py`, `tests/test_db_security.py`, `tests/test_user_isolation.py` |
| `API-3` | The vision model is loaded once per process, not per photo. | Repeated `/analyze/image` requests share one detector instance; shared-model inference is serialised. | `tests/test_api.py::test_vision_model_is_loaded_once_across_requests` |
| `OPS-1` | Health/readiness expose no secrets and report degraded dependencies. | Existing contract unchanged. | `tests/test_api.py`, `tests/test_deploy.py` (existing suite) |

### Data storage and sessions

The slice adds per-user email/password accounts with owner-scoped private
workspaces (normal users only see and review their own records; administrators
see the deployment-wide workspace). The storage hardening contract is:

| ID | Requirement | Acceptance criteria | Tests |
|---|---|---|---|
| `STORE-1` | SQLite and memory vector files are private and integrity-checked. | Existing `0644` database files are tightened to `0600`; every SQLite connection enables foreign keys and `secure_delete`; deleting an event cascades reports and reviews. | `tests/test_db_security.py::test_sqlite_file_is_private_and_integrity_pragmas_are_enabled`, `::test_deleting_event_cascades_reports_and_reviews` |
| `STORE-2` | Admin and normal-user sessions are opaque, server-side, and revocable. | Cookie carries a random token; only its SHA-256 hash is stored (in `admin_sessions` or `user_sessions`); logout revokes the row and replaying the old cookie fails; switching accounts revokes the prior cookie; absolute expiry, idle timeout, and admin password rotation invalidate sessions. Normal-account passwords are stored only as salted scrypt hashes. | `tests/test_db_security.py::test_login_stores_only_hashed_session_token_and_logout_revokes`, `::test_sessions_respect_absolute_expiry_and_idle_timeout`, `::test_password_rotation_invalidates_existing_sessions`, `tests/test_user_isolation.py::test_registration_hashes_passwords_and_stores_only_session_hashes`, `::test_user_sessions_respect_expiry_idle_timeout_and_logout` |
| `STORE-3` | Stored incident data requires authentication and is owner-scoped. | `/reports`, `/reports/{id}`, `/stats`, and reviews return `401` anonymously and are scoped to the signed-in normal user; foreign or missing report/review IDs return `404`; reviewers are forced to the account email; administrators see all owners. Production never opens a shared workspace; a local open workspace exists only in non-prod with no admin credential and zero normal users, and closes after the first registration. Policy reads, private previews, and chat stay usable; cookie writes reject cross-site metadata. | `tests/test_db_security.py::test_incident_reads_require_admin_session_when_auth_is_configured`, `::test_cookie_writes_reject_cross_site_fetch_metadata`, `tests/test_deploy.py`, `tests/test_user_isolation.py::test_users_are_isolated_across_uploads_reports_reviews_and_stats`, `::test_open_local_workspace_closes_after_the_first_registration`, `::test_production_never_opens_a_shared_workspace` |
| `STORE-4` | PostgreSQL transport is explicit and Compose has no default DB password. | Effective DSNs apply `sslmode`/`sslrootcert` without losing credentials; production PostgreSQL without TLS fails startup; Compose requires `VIGIL_POSTGRES_PASSWORD`. | `tests/test_db_security.py::test_postgres_ssl_settings_are_applied_without_losing_credentials`, `::test_production_postgres_requires_an_explicit_tls_choice`, `::test_compose_requires_generated_postgres_password` |
| `STORE-5` | Memory vector persistence is private and atomic. | Store file is written `0600` via temp-file replacement and tightened on load. | `tests/test_db_security.py::test_memory_vector_store_writes_and_reloads_a_private_file` |
| `STORE-6` | Account isolation also covers uploads and chat. | Identical upload filenames from different accounts produce distinct owner-namespaced event IDs and never collide/overwrite; repository rejects cross-owner event overwrites; user A/B uploads, listings, stats, detail, and reviews are disjoint; admin sees all; chat is ephemeral (not persisted) and signed-in users can reach the model when visitors cannot. | `tests/test_user_isolation.py::test_users_are_isolated_across_uploads_reports_reviews_and_stats`, `::test_repository_refuses_to_overwrite_another_owners_event`, `::test_chat_for_a_signed_in_user_is_model_backed_but_never_persisted` |

### Policy chat

| ID | Requirement | Acceptance criteria | Tests |
|---|---|---|---|
| `CHAT-1` | Provider credentials never reach the browser; model-backed chat is a same-origin server proxy. | Browser sends question/history/photo snapshot (plus a bounded active-frame thumbnail for visual questions) only to `POST /chat`; static assets and chat/health/OpenAPI responses contain no API key, admin token, or echoed image; browser code never sets an `Authorization` header. | `tests/test_chat.py::test_chat_never_exposes_server_secrets`, `::test_chat_response_does_not_echo_uploaded_image`, `tests/test_demo.py::test_app_signs_in_with_the_session_cookie`, `::test_app_renders_a_grounded_policy_chat_sidebar` |
| `CHAT-2` | Answers stay grounded in indexed clauses. | Explicit clause and photo-context questions return verbatim verified citations with full clause metadata; photo questions can be answered from the active image/context with no citations; unknown clauses are refused; model replies citing unknown or unretrieved clause IDs, or citing clauses unsupported in the answer, are rejected and replaced by the local verified answer with a notice; provider failures use the same fallback. | `tests/test_chat.py::test_explicit_clause_answer_is_grounded_and_verifiable`, `::test_photo_context_overview_cites_every_finding`, `::test_photo_question_forwards_image_and_accepts_uncited_answer`, `::test_unknown_clause_is_refused_without_inventing_text`, `::test_model_invented_clause_falls_back_to_verified_local_answer`, `::test_model_answer_mentioning_unsupported_clause_is_rejected`, `::test_provider_error_falls_back_to_local_policy_answer` |
| `CHAT-3` | Chat spend and model access are controlled server-side. | `POST /chat` validates request size/history, enforces a per-client rate limit with `Retry-After`, works for visitors when admin auth is enabled, and skips the model for visitors when `VIGIL_CHAT_VISITOR_MODEL=false` while signed-in accounts keep model replies; chat history is browser-ephemeral and never stored in SQL. | `tests/test_chat.py::test_chat_validation_rejects_empty_and_oversized_payloads`, `::test_chat_rate_limit_returns_retry_after`, `::test_chat_works_for_visitors_when_admin_auth_is_configured`, `::test_visitor_chat_skips_model_when_configured`, `tests/test_user_isolation.py::test_chat_for_a_signed_in_user_is_model_backed_but_never_persisted` |

## Error contracts

| Condition | HTTP | Body |
|---|---|---|
| Non-image / corrupt / unsupported format | `422` | `{"detail": "<actionable message>"}` |
| Too many pixels | `422` | `{"detail": "image is too large ..."}` |
| Over byte limit | `413` | `{"detail": "image exceeds the N MB upload limit"}` |
| Missing vision extra | `501` | existing message |
| LLM failure | `200` | Report with `needs_human_review=true`, `grounded=false`, no citations |
| Chat provider failure / unverifiable model reply | `200` | Verified local reply with `mode=local` and a `notice` |
| Chat rate limit exceeded | `429` | `{"detail": "too many chat messages; try again later"}` with `Retry-After` |
| Invalid chat payload | `422` | Empty/oversized message or more than 8 history turns |
| Invalid email/password payload | `422` | Malformed email or password shorter than 8 characters on registration |
| Duplicate account email | `409` | `{"detail": "email already registered"}` |
| Wrong normal-account or admin credentials | `401` | Uniform `{"detail": "incorrect email or password"}` for accounts; no session cookie set |
| Registration disabled | `403` | `{"detail": "account registration is disabled"}` |
| Cross-origin sign-in, registration, logout, or cookie-backed write | `403` | Rejected before mutating state or issuing a cookie |
| Foreign or missing report/review under a normal account | `404` | `{"detail": "report not found"}` (does not reveal whether another owner has it) |

## Verification

```bash
uv run pytest -q
uv run ruff check .
uv run ruff format --check .
uv run mypy
```
