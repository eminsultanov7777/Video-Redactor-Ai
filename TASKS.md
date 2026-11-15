# Work Breakdown Structure & Task Master Register
## GTA VI Content Factory & AI Agent City

---

### 1. Task Classification & Traceability System

Every task in this register adheres to a standardized hierarchy:
* **Task ID Format:** `TSK-P{Phase}-{Department/Subsystem}-{Sequential Number}`
  * `P0`: Architectural Foundation (Blueprint Phase)
  * `P1`: Core Engine & Deterministic Foundation
  * `P2`: Research Corporation & Knowledge Base
  * `P3`: Production Corporation & Media Rendering Pipeline
  * `P4`: Distribution, Analytics & MVP Release
  * `P5`: Babylon.js 3D Agent City (Future Expansion)
* **Metadata Fields per Task:**
  - **Dependencies:** Explicit prerequisite tasks.
  - **MVP vs Future:** Explicit flag distinguishing MVP essentials from Phase 5+ expansions.
  - **Acceptance Criteria:** Objective, verifiable pass/fail conditions.
  - **Testing Requirements:** Specific automated or manual test cases required.
  - **Estimated Cost Drivers:** Cloud/API cost variables associated with the task.
  - **Unverified Assumptions (TBD):** Hypotheses requiring empirical validation.
  - **Rollback & Recovery:** Procedures if implementation fails or introduces instability.

---

### 2. Phase 0: Architectural Blueprint & Governance

#### `TSK-P0-ARCH-01`: Systems Architecture & Blueprint Authoring
* **Scope:** Author the foundational architecture and planning documentation suite (Master Plan, Architecture, Tasks, AI Strategy, Cost Control, Testing, Decisions, Agents, Risks).
* **Dependencies:** None.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** All 9 core Markdown documents authored, cross-linked with valid relative Markdown links, checked for internal consistency, and adhering to all project constraints. Cross-document links are relative links to `MASTER_PLAN.md`, `ARCHITECTURE.md`, `TASKS.md`, `AI_STRATEGY.md`, `COST_CONTROL.md`, `TESTING.md`, `DECISIONS.md`, `AGENTS.md`, and `RISKS_AND_ASSUMPTIONS.md`.
* **Testing Requirements:** Documentation review for circular dependencies, missing constraints, and contradiction checks.
* **Estimated Cost Drivers:** $0.00 (Zero API cost).
* **Unverified Assumptions (TBD):** Assumption that SQLite WAL mode will sustain concurrent writes of 4 workers without thread lock bottlenecks (TBD — benchmark in P1).
* **Rollback & Recovery:** Revert Git commit to previous revision if architectural parameters are rejected.

#### `TSK-P0-GATE-02`: Phase 0 Blueprint Gate
* **Dependencies:** `TSK-P0-ARCH-01`.
* **Acceptance Criteria:** All nine blueprint documents exist; task IDs are unique; every dependency resolves; graph is acyclic; each phase has measurable entry/exit criteria; ownership boundaries are documented; external facts carry source/date/status/consequence; no critical blocker is hidden.

---

### 3. Phase 1: Core Engine & Deterministic Foundation

#### `TSK-P1-ENG-01`: Project Repository & Environment Scaffolding
* **Subtasks:**
  - `TSK-P1-ENG-01.1`: Create Python 3.11 virtual environment and project structure (`src/`, `tests/`, `config/`, `skills/`, `storage/`).
  - `TSK-P1-ENG-01.2`: Configure `pyproject.toml` with pinned core dependencies (FastAPI, Uvicorn, Pydantic v2, SQLAlchemy 2.0, aiosqlite, python-dotenv, filelock).
  - `TSK-P1-ENG-01.3`: Implement deterministic configuration loader using environment variables and Pydantic `BaseSettings`.
* **Dependencies:** `TSK-P0-ARCH-01`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** `pytest` runs cleanly; settings load with strict validation; directory structure matches specification.
* **Testing Requirements:** Unit test verifying configuration validation and path resolution.
* **Estimated Cost Drivers:** $0.00.
* **Unverified Assumptions (TBD):** None.
* **Rollback & Recovery:** Delete virtual environment and reset branch.

#### `TSK-P1-DB-02`: Database Schema, SQLite WAL, Event Outbox & State Machine Engine
* **Subtasks:**
  - `TSK-P1-DB-02.1`: Define SQLAlchemy 2.0 schema for `topics`, `jobs`, `tasks`, `cost_ledger` (with `cost_category`), `assets`, `claims`, `media_rights_registry`, and `event_outbox`.
  - `TSK-P1-DB-02.2`: Configure SQLite connection factory with WAL mode (strictly enforcing single-writer serialization and same-host local execution), foreign keys, and 10-second busy timeout pragmas.
  - `TSK-P1-DB-02.3`: Implement canonical finite state machine (FSM) transitions for jobs (`DRAFT_QUEUED`, `RESEARCHING`, `SCRIPTING`, `VOICING`, `RENDERING`, `PENDING_REVIEW`, `APPROVED`, `PUBLISHING`, `PUBLISHED`, `PUBLISH_VERIFICATION_REQUIRED`, `REVISION_REQUESTED`, `REJECTED`, `CANCELLED`, `FAILED`, `RECOVERING`, `HOLD_BUDGET_EXCEEDED`); `APPROVED` does not imply publishing and only Phase 4 publisher may enter `PUBLISHING`. Define task states (`PENDING`, `RUNNING`, `COMPLETED`, `FAILED`, `SKIPPED`, `CANCELLED`).
  - `TSK-P1-DB-02.4`: Implement Alembic migration harness for forward and backward schema changes.
  - `TSK-P1-DB-02.5`: Implement durable startup recovery reconciliation sweep (scans for interrupted jobs on backend restart, verifies workspace checkpoints, and requeues them safely without data loss; noting that `asyncio.TaskGroup` governs coroutine lifecycles during active runtime, while SQLite ensures durable state persistence across restarts).
  - `TSK-P1-DB-02.6`: Implement Event Outbox writer persisting immutable `AgentCityEvent` records to SQLite `event_outbox` table for all state transitions (real-time SSE streaming deferred to Phase 5).
* **Dependencies:** `TSK-P1-ENG-01`, `TSK-P1-CHK-07`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** SQLite operates in WAL mode with single-writer serialization and same-host guarantees; invalid state transitions raise `InvalidStateTransitionError`; application restart recovery sweep correctly detects and recovers interrupted in-flight jobs; all transitions append to `event_outbox`.
* **Testing Requirements:** Concurrency unit tests firing 20 concurrent transactions to verify zero `SQLITE_BUSY` errors; process restart simulation verifying recovery sweep restores interrupted jobs.
* **Estimated Cost Drivers:** $0.00.
* **Unverified Assumptions (TBD):** SQLite concurrency limits on high-frequency ledger writes under single-writer serialization (TBD).
* **Rollback & Recovery:** Run Alembic downgrade migration (`alembic downgrade -1`).

#### `TSK-P1-FS-03`: Application-Level Isolated Workspace & File Staging Manager
* **Subtasks:**
  - `TSK-P1-FS-03.1`: Implement `WorkspaceManager` class creating ephemeral folders `storage/workspaces/{job_id}/` with application-level path traversal validation (hardened OS containerization deferred).
  - `TSK-P1-FS-03.2`: Implement atomic file writer writing to `.tmp` files before OS renaming.
  - `TSK-P1-FS-03.3`: Implement read-only mount simulator for `storage/shared/` preventing worker write operations.
  - `TSK-P1-FS-03.4`: Implement workspace cleanup and archiving routine on job completion or failure.
* **Dependencies:** `TSK-P1-ENG-01`, `TSK-P1-CHK-07`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Windows path normalization and traversal attempts are rejected; writes stay within the job workspace; temporary writes are atomically promoted; cleanup preserves verified checkpoint artifacts, final outputs, logs, and manifests.
* **Testing Requirements:** Security unit test verifying directory traversal attacks (`../../`) are blocked and raise `SecurityException`.
* **Estimated Cost Drivers:** Local disk I/O only ($0.00).
* **Unverified Assumptions (TBD):** Windows file lock behavior during rapid rename operations (TBD).
* **Rollback & Recovery:** Remove generated workspace folders.

#### `TSK-P1-TG-04`: Telegram Bot Control & Review Gateway
* **Subtasks:**
  - `TSK-P1-TG-04.1`: Implement Telegram Bot listener using `python-telegram-bot` (long polling in development, webhook ready).
  - `TSK-P1-TG-04.2`: Restrict bot access strictly to whitelisted `ADMIN_TELEGRAM_USER_ID`.
  - `TSK-P1-TG-04.3`: Implement `/status`, `/queue`, and `/budget` administrative commands.
  - `TSK-P1-TG-04.4`: Implement interactive video review card with video clip upload and inline keyboard enforcing canonical states: `[ Approve ]` (record privacy selection: `Unlisted` [default], `Public`, `Private`; upload is a separate Phase 4 action), `[ Request Revision ]`, and `[ Reject & Archive ]`.
* **Dependencies:** `TSK-P1-DB-02`, `TSK-P1-DSP-05`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Unauthenticated users receive no protected status or review data; admin receives the review artifact and action buttons; approval with privacy choice transitions `PENDING_REVIEW` to `APPROVED` only. Phase 4 publisher alone may transition an approved job to `PUBLISHING`.
* **Testing Requirements:** Mock Telegram API test verifying callback query routing and payload validation.
* **Estimated Cost Drivers:** No assumed fee; Telegram limits, delivery behavior, and any applicable terms remain TBD until verified.
* **Unverified Assumptions (TBD):** Review artifact size and delivery constraints.
* **Rollback & Recovery:** Disable bot runner; fall back to local CLI review command (`python -m src.cli.review`).

#### `TSK-P1-DSP-05`: Dispatcher & Worker Lifecycle
* **Subtasks:** Receive ready jobs; check stage dependencies and worker capacity; select the registered execution path; claim eligible work atomically and prevent duplicate execution; create bounded worker tasks; enforce legal state transitions; persist attempts and outcomes; handle success, exceptions and timeouts per job; cancel/join workers and child processes on graceful shutdown; recover abandoned claims at startup.
* **Dependencies:** `TSK-P1-DB-02`, `TSK-P1-FS-03`, `TSK-P1-CHK-07`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Deterministic mock jobs prove dependency gating, capacity limits, path selection, single claims, success/failure/timeout isolation, graceful shutdown and restart recovery; one job exception does not cancel other workers or Telegram polling; no orphan child process remains; only checkpoint-valid work resumes.
* **Testing Requirements:** Mock lifecycle tests for duplicate claims, cancellation, crash, and recovery.
* **Estimated Cost Drivers:** Local compute only.
* **Unverified Assumptions (TBD):** Worker concurrency and host resource limits.
* **Rollback & Recovery:** Stop dispatcher; preserve database and checkpoint manifest; resume after reconciliation.

#### `TSK-P1-BUD-06`: Budget Governor, Reservations & Circuit Breakers
* **Subtasks:** Atomically reserve estimated cost before any paid request; reject requests when reservation would exceed per-job, rolling 24-hour, or calendar-month caps; settle actual cost after response and release unused reservation; record usage, provider, price source/date, and estimate basis; freeze new paid work on cap breach.
* **Dependencies:** `TSK-P1-DB-02`, `TSK-P1-DSP-05`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Concurrent reservation tests prove aggregate outstanding reservations plus actual spend never exceed the applicable cap; settlement is idempotent; failed/unknown-cost calls retain a conservative reservation until reconciled; paid call is not issued without a reservation.
* **Testing Requirements:** Concurrent boundary tests for job/daily/monthly caps, release/settlement, and restart.
* **Estimated Cost Drivers:** Costs priced from verified catalog or provider invoice; unknown estimates block paid execution.
* **Unverified Assumptions (TBD):** Provider usage and billing precision; price-source verification cadence.
* **Rollback & Recovery:** Freeze paid calls, reconcile reservations against provider usage, then resume only after ledger validation.

#### `TSK-P1-CHK-07`: Checkpoint Manifests & Recovery Contract
* **Subtasks:** Write a versioned manifest atomically after each completed stage; for each artifact record input hash, output checksum, revision number, artifact location, completion state and UTC creation timestamp; include manifest/schema version and stage status; validate hashes and required outputs before resume; retain last known-good checkpoint and final outputs; prune only invalid temporary artifacts.
* **Dependencies:** `TSK-P1-ENG-01`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Simulated interruption at each stage resumes from the last valid manifest; missing/corrupt artifact causes safe rerun of that stage; cleanup never deletes the last valid checkpoint; Windows atomic replace behavior is verified.
* **Testing Requirements:** Restart, corrupt-manifest, missing-file, and cleanup tests on Windows.
* **Estimated Cost Drivers:** Local disk only.
* **Unverified Assumptions (TBD):** Windows durability semantics for rename/flush under power loss.
* **Rollback & Recovery:** Preserve prior manifest and artifacts; recover from last validated checkpoint or restart the affected stage.

#### `TSK-P1-BCK-09`: Database Backup & Restore
* **Subtasks:** Define backup artifact format and destination; create consistent SQLite backups without copying an unsafe live database state; retain dated backups per configurable policy; validate integrity and rehearse restore to a separate database; reconcile jobs, cost ledger, and outstanding reservations before service resumes.
* **Dependencies:** `TSK-P1-DB-02`, `TSK-P1-CHK-07`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** A backup is restored to a separate Windows-host database; SQLite integrity and schema checks pass; sample jobs, manifests, settled costs, and reservations reconcile. Use the canonical configurable rotation policy: 7 daily, 4 weekly and 6 monthly verified backups, plus off-device copy; cadence/recovery-point objective is configured before production and restore is rehearsed monthly.
* **Testing Requirements:** Backup/restore rehearsal with active and settled fixture records; corrupted backup rejection.
* **Estimated Cost Drivers:** Local storage; capacity TBD.
* **Unverified Assumptions (TBD):** Off-device destination and recovery-point/time objective; set before production. Retention policy is 7 daily, 4 weekly and 6 monthly.
* **Rollback & Recovery:** Keep source database and prior backup immutable until restored copy is validated.

#### `TSK-P1-GATE-08`: Phase 1 Exit Gate
* **Dependencies:** `TSK-P1-ENG-01`, `TSK-P1-DB-02`, `TSK-P1-FS-03`, `TSK-P1-TG-04`, `TSK-P1-DSP-05`, `TSK-P1-BUD-06`, `TSK-P1-CHK-07`, `TSK-P1-BCK-09`.
* **Acceptance Criteria:** Evidence package shows mock job completes through `PENDING_REVIEW` and `APPROVED`; no publish state is entered; concurrent budget boundary tests pass; restart/checkpoint recovery passes; Windows cleanup leaves no child processes; all artifacts remain within workspace.
* **Dependencies for next phase:** Phase 2 work starts only after this gate passes.

---

### 4. Phase 2: Research Corporation & Knowledge Base

#### `TSK-P2-KB-01`: GTA VI Lore & Fact Knowledge Base (FTS5 Keyword Search)
* **Subtasks:**
  - `TSK-P2-KB-01.1`: Create SQLite FTS5 (Full-Text Search) table for verified GTA VI facts (Trailer 1 analysis, official press releases, Vice City locations, characters Jason & Lucia).
  - `TSK-P2-KB-01.2`: Populate initial verified facts seed file (`data/knowledge_base/verified_lore.json`).
  - `TSK-P2-KB-01.3`: Implement deterministic BM25 keyword query parser (noting that FTS5 is strictly full-text search; dense vector cosine similarity requires separate embeddings/extensions and is deferred until topic complexity justifies it).
  - `TSK-P2-KB-01.4`: Implement fact lookup interface `lookup_claims(query: str, top_k: int = 5)` using FTS5 match scoring.
* **Dependencies:** `TSK-P1-DB-02`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Fact lookup returns relevant verified lore snippets within 20ms using FTS5 without external API calls; zero vector embedding overhead.
* **Testing Requirements:** Retrieval benchmark testing precision and recall against 20 known GTA VI benchmark queries using FTS5 BM25.
* **Estimated Cost Drivers:** $0.00 (Local SQLite FTS5).
* **Unverified Assumptions (TBD):** FTS5 BM25 recall adequacy for colloquial gaming phrasing without dense semantic embeddings (TBD).
* **Rollback & Recovery:** Drop FTS5 index and reload from seed JSON.

#### `TSK-P2-SCR-02`: Permitted Research Ingestion Connectors
* **Subtasks:**
  - `TSK-P2-SCR-02.1`: Implement the official YouTube channel Atom feed as the first connector after endpoint behavior verification; accept manually supplied Rockstar Newswire URLs.
  - `TSK-P2-SCR-02.2`: Normalize source records into the common lead contract and persist source URL, retrieval time, and content hash.
  - `TSK-P2-SCR-02.3`: Implement YouTube channel Atom feed parser as the single MVP connector; no Newswire feed/API assumption.
  - `TSK-P2-SCR-02.4`: Keep Reddit (OAuth and commercial terms), Twitch, TikTok, Instagram, X and forum connectors deferred pending compliant access, terms, quota and cost verification. YouTube Data API metadata is a separately gated permitted source.
* **Dependencies:** `TSK-P1-GATE-08`, `TSK-P1-DB-02`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** The official YouTube channel Atom feed ingests fixture-backed records; manual URL intake handles Rockstar Newswire. YouTube Data API metadata is enabled only after current terms/quota review; other connectors are deferred. No scraping, undocumented Rockstar endpoints, or block evasion.
* **Testing Requirements:** Fixture tests replaying a stored RSS response and malformed/unavailable feed cases.
* **Estimated Cost Drivers:** Local processing; feed availability and terms are TBD.
* **Unverified Assumptions (TBD):** Exact YouTube channel Atom endpoint behavior and applicable terms.
* **Rollback & Recovery:** Temporarily disable individual failing connectors via config flags.

#### `TSK-P2-DEDUP-03`: Deduplication, Deterministic Caching & Topic Scorer
* **Subtasks:**
  - `TSK-P2-DEDUP-03.1`: Implement SHA-256 URL and content normalization hash checking against previously processed items.
  - `TSK-P2-DEDUP-03.2`: Implement deterministic token/keyword set overlap (Jaccard similarity threshold: >0.75 = duplicate) against topics processed within the last 30 days (dense vector cosine similarity deferred).
  - `TSK-P2-DEDUP-03.3`: Implement deterministic viral scoring heuristic (Upvotes, Comment Velocity, Age Decay, Keyword Weighting).
  - `TSK-P2-DEDUP-03.4`: Output deduplicated candidate-topic records to SQLite `topics` table; the pitch task alone creates validated `TopicPitch` records.
* **Dependencies:** `TSK-P2-KB-01`, `TSK-P2-SCR-02`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Duplicate seeded inputs resolve to one candidate; scoring is deterministic; output is not considered an approved pitch until claim verification and pitch validation pass.
* **Testing Requirements:** Unit test feeding 10 duplicate test posts with varying wording; assert 1 passes and 9 are discarded.
* **Estimated Cost Drivers:** $0.00 (Deterministic hashing and set operations).
* **Unverified Assumptions (TBD):** Jaccard token overlap threshold tuning for viral rumor rephrasings (TBD).
* **Rollback & Recovery:** Clear cache table in database.

#### `TSK-P2-MED-04`: Original Media Intake & Media Rights Registry
* **Subtasks:**
  - `TSK-P2-MED-04.1`: Create `media_rights_registry` database table schema (`media_id`, `job_id`, `source_url`, `creator_or_rights_holder`, `timestamps`, `asset_owner`, `rights_basis`, `permission_evidence`, `allowed_platforms`, `commercial_use_status`, `expiry_or_restrictions`, `review_status`).
  - `TSK-P2-MED-04.2`: Implement media intake pipeline prioritizing user-owned original gameplay recordings and licensed/permitted material. (Explicitly prohibit any reliance on clip length <4s, zoom, overlays, or subtitles as automated fair-use justifications).
  - `TSK-P2-MED-04.3`: Configure pre-launch content strategy (tracking official trailer/press announcements by source URL, lore analysis, and hoax debunking; media reuse remains gated by rights); define launch-week coverage workflow for rapid intake; define post-launch workflow (ingesting user-owned original gameplay recordings following the November 19, 2026 release). **Launch readiness invariant:** the full automated production system is NOT guaranteed to be operational by November 19, 2026 — manual fallback workflows must be documented for each sub-pipeline.
  - `TSK-P2-MED-04.4`: Implement rights-validation gate ensuring no asset is passed to a renderer without an active, verified registry entry.
* **Dependencies:** `TSK-P1-DB-02`, `TSK-P1-FS-03`, `TSK-P1-GATE-08`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Every media asset referenced in production has a complete rights record including source URL, creator/rightsholder, source timestamp/range, asset owner, rights basis, permission evidence, allowed platforms, commercial-use status, expiry/license restrictions and review status. Unverified or commercially uncertain Rockstar/third-party assets receive `RIGHTS_REVIEW_REQUIRED` and are rejected by the renderer/publisher. No reliance on clip length <4s, zoom, overlays, or subtitles as automatic fair-use justifications — all clips require verified registry entries regardless of transformation applied.
* **Testing Requirements:** Rights enforcement unit test asserting that unverified or expired assets throw `UnauthorizedMediaException`.
* **Estimated Cost Drivers:** Local storage only ($0.00).
* **Unverified Assumptions (TBD):** Volume of user-owned gameplay recordings available at launch (TBD).
* **Rollback & Recovery:** Remove unverified assets from the shared media depot.

#### `TSK-P2-VER-05`: Research Claim Verification
* **Subtasks:** Extract atomic claims from each lead; query verified lore and official source records; label claims `VERIFIED`, `UNVERIFIED`, or `CONTRADICTED`; preserve evidence references and retrieval time; prevent unverified/contradicted claims from being presented as facts.
* **Dependencies:** `TSK-P2-KB-01`, `TSK-P2-SCR-02`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Every pitch fact links to a source/evidence record; seeded supported, unsupported, and contradicted claims receive expected labels; unsupported claims are clearly marked as speculation or excluded.
* **Testing Requirements:** Deterministic fixture suite for all three labels and missing evidence.
* **Estimated Cost Drivers:** Local FTS5 only for MVP.
* **Unverified Assumptions (TBD):** Coverage and freshness of the verified source corpus.
* **Rollback & Recovery:** Revert verifier rules/data version; preserve claim evidence history.

#### `TSK-P2-PIT-06`: Topic Pitch Generation & Validation
* **Subtasks:** Build one pitch from deduplicated leads and verified claims; generate three distinct hook concepts using deterministic templates for MVP; validate required fields and evidence.
* **Dependencies:** `TSK-P2-DEDUP-03`, `TSK-P2-VER-05`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** A valid pitch has a unique topic ID, topic/title, target-audience relevance, why it is interesting, target angle, supporting evidence-linked sources and important timestamps where applicable, freshness/score inputs, at least one verified claim (or explicit speculation label), three distinct hooks, suggested video format, rights/source eligibility status, confidence/verification status, rights-cleared media tags or explicit no-media requirement, and passes schema/dedup validation. Invalid or unsupported pitches cannot be approved for production.
* **Testing Requirements:** Valid/invalid pitch fixtures, duplicate rejection, evidence traceability.
* **Estimated Cost Drivers:** $0 MVP deterministic templates.
* **Unverified Assumptions (TBD):** Human usefulness threshold for pitch quality.
* **Rollback & Recovery:** Retain prior pitch version and source links; return invalid pitch to research queue.

#### `TSK-P2-GATE-07`: Phase 2 Exit Gate
* **Dependencies:** `TSK-P2-KB-01`, `TSK-P2-SCR-02`, `TSK-P2-DEDUP-03`, `TSK-P2-MED-04`, `TSK-P2-VER-05`, `TSK-P2-PIT-06`.
* **Acceptance Criteria:** Evidence package contains ten fixture-backed valid pitches; all claims are evidence-linked or explicitly marked speculation; duplicates are rejected; media rights validation blocks unverified assets.
* **Dependencies for next phase:** Phase 3 production work starts only after this gate passes.

---

### 5. Phase 3: Production Corporation & Media Rendering Pipeline

#### `TSK-P3-RTR-01`: Configurable Single-Provider AI Router & Model Catalog
* **Subtasks:**
  - `TSK-P3-RTR-01.1`: Implement a minimal provider adapter for one selected provider using a stable request/response contract; additional providers are deferred.
  - `TSK-P3-RTR-01.2`: Implement a configurable one-provider/one-model catalog with `provider`, `model_id`, `availability_status`, `tested_at`, and verified `pricing_snapshot` (source/date); `TBD` entries cannot execute.
  - `TSK-P3-RTR-01.3`: Implement bounded retry for transient errors and fail closed on exhausted retries; multi-provider cascade is deferred.
  - `TSK-P3-RTR-01.4`: Create a versioned script skill loader; separate hook-generator skill is deferred.
  - `TSK-P3-RTR-01.5`: Implement Phase 3 model availability and pricing verification check (verifies active endpoints and current per-token costs prior to live execution).
* **Dependencies:** `TSK-P2-GATE-07`, `TSK-P1-BUD-06`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Router loads one configured primary provider and one verified model entry from local catalog; no model ID or price is hardcoded; unavailable or unpriced model blocks paid execution; output conforms to Pydantic contract. Provider fallback is deferred.
* **Testing Requirements:** Mock timeout/429/500 behavior, fail-closed behavior, and catalog schema validation; no live calls.
* **Estimated Cost Drivers:** TBD until provider/model and current pricing are verified; every paid request is reserved and settled by `TSK-P1-BUD-06`.
* **Unverified Assumptions (TBD):** Active endpoint availability and pricing at implementation time.
* **Rollback & Recovery:** Pause paid dispatch and manually select a newly verified provider/model by configuration and adapter; no automatic fallback.

#### `TSK-P3-SCR-02`: Scriptwriting & Scene Timing Synthesizer
* **Subtasks:**
  - `TSK-P3-SCR-02.1`: Author `skills/v1/script_short.yaml` optimized for high-retention GTA VI Shorts with strict pacing:
    - 45-second Short: $115–130$ spoken words (~$2.6–2.8$ words/sec).
    - 50-second Short: $130–140$ spoken words.
    - 58-second Short: $145–155$ spoken words.
  - `TSK-P3-SCR-02.2`: Implement 3-second hook generator (controversial question, visual mystery, or breaking revelation).
  - `TSK-P3-SCR-02.3`: Implement deterministic word count and pacing validator enforcing the exact word bounds above.
  - `TSK-P3-SCR-02.4`: Generate structured scene timeline specifying B-roll visual tags (matched to `media_rights_registry`), caption emphasis words, and sound effect cues.
* **Dependencies:** `TSK-P3-RTR-01`, `TSK-P2-PIT-06`, `TSK-P2-GATE-07`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Generated scripts fit strictly within target duration bounds; pass pacing validation without human edits.
* **Testing Requirements:** Synthetic script generation test validating 50 generated scripts against pacing and schema rules.
* **Estimated Cost Drivers:** TBD until the selected model and current price are verified; paid calls are blocked until then.
* **Unverified Assumptions (TBD):** Viewer retention impact of deterministic pacing rules (TBD).
* **Rollback & Recovery:** Roll back skill definition YAML to previous version.

#### `TSK-P3-AUD-03`: Voiceover Synthesis & Whisper Word Alignment
* **Subtasks:**
  - `TSK-P3-AUD-03.1`: Select one TTS path after verifying current terms, availability, Windows behavior and price; no second engine or fallback is maintained.
  - `TSK-P3-AUD-03.2`: Implement audio cache keying on SHA-256 of voiceover text.
  - `TSK-P3-AUD-03.3`: Compare local faster-whisper with Groq-hosted Whisper on accuracy, word timestamps, speed, RAM/CPU/GPU, privacy, price and reliability. Select one; faster-whisper requires a local hardware benchmark.
  - `TSK-P3-AUD-03.4`: Output normalized `captions.json` containing word timestamps, capitalization, and punctuation.
* **Dependencies:** `TSK-P1-FS-03`, `TSK-P3-SCR-02`, `TSK-P1-BUD-06`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** TTS voice passes a blind human rubric on at least three representative scripts, with intelligibility, pronunciation errors, pacing/artifacting and preference recorded; reviewers set pass threshold before scoring. STT timing/accuracy and resource use are benchmarked against labeled fixtures; no unmeasured tolerance is claimed.
* **Testing Requirements:** Audio alignment test comparing Whisper output against known ground-truth audio clips; mock test using valid uncompressed RIFF/WAV encoder (`wave` module) and valid MP3 test fixture.
* **Estimated Cost Drivers:** TTS path cost remains TBD until verified; local processing is measured as host resource use.
* **Unverified Assumptions (TBD):** Host machine CPU/GPU capability for local `faster-whisper` inference speed (TBD).
* **Rollback & Recovery:** Retry within configured bounds, then fail the stage and resume from last valid checkpoint; alternate TTS is deferred.

#### `TSK-P3-VID-04`: FFmpeg Template Rendering & Benchmark
* **Subtasks:**
  - `TSK-P3-VID-04.1`: Implement the MVP FFmpeg renderer interface and simple reusable template; no Remotion/HyperFrames dependency.
  - `TSK-P3-VID-04.2`: Create one minimal vertical-video template with captions and rights-cleared background media; optional motion effects are deferred.
  - `TSK-P3-VID-04.3`: Pass structured file manifests to FFmpeg using safe argument arrays and no shell; subtitle/overlay inputs remain staged files.
  - `TSK-P3-VID-04.4`: Serialize memory-intensive media work through the shared heavy-media slot.
  - `TSK-P3-VID-04.5`: Verify the chosen FFmpeg binary build, version, configuration flags and linked components; record provenance and licensing review.
* **Dependencies:** `TSK-P1-FS-03`, `TSK-P2-MED-04`, `TSK-P3-AUD-03`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** On the named implementation host, a repeatable benchmark records configuration, render duration, output integrity and resource use. Performance threshold is set only after measurement; no unmeasured speed guarantee. Licensing eligibility is documented before production use.
* **Testing Requirements:** Headless render test executing mock job in CI environment, checking output video resolution and audio track.
* **Estimated Cost Drivers:** Host compute and renderer license costs are TBD until measured/verified.
* **Unverified Assumptions (TBD):** Measured FFmpeg host resource use and exact binary build/license review (TBD).
* **Rollback & Recovery:** Re-run within bounded resource limits; if FFmpeg proves insufficient for required motion graphics, open a decision to compare either Remotion or HyperFrames, never both as MVP dependencies.

#### `TSK-P3-FF-05`: FFmpeg Post-Processing, Audio Mix & Final Mastering
* **Subtasks:**
  - `TSK-P3-FF-05.1`: Implement deterministic FFmpeg pipeline for background music ducking (sidechain compression against voiceover).
  - `TSK-P3-FF-05.2`: Add sound effects (whoosh, pop, hit) at timestamps defined by script cues.
  - `TSK-P3-FF-05.3`: Apply loudness normalization using a target validated for the selected YouTube format; document target and measure output.
  - `TSK-P3-FF-05.4`: Output final `master.mp4` and generate low-res 480p preview clip for Telegram approval.
* **Dependencies:** `TSK-P3-VID-04`, `TSK-P1-BUD-06`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** `master.mp4` complies strictly with platform audio levels (-14 LUFS); video file size under 40MB; preview under 15MB.
* **Testing Requirements:** Automated FFprobe test asserting resolution, audio channels, loudness, and container integrity.
* **Estimated Cost Drivers:** Local CPU only ($0.00).
* **Unverified Assumptions (TBD):** FFmpeg sidechain ducking filter complexity and execution time on Windows (TBD).
* **Rollback & Recovery:** Re-run master step without audio ducking filter if FFmpeg encounters filtergraph error.

#### `TSK-P3-GATE-08`: Phase 3 Production Gate
* **Dependencies:** `TSK-P3-RTR-01`, `TSK-P3-SCR-02`, `TSK-P3-AUD-03`, `TSK-P3-VID-04`, `TSK-P3-FF-05`, `TSK-P1-CHK-07`.
* **Acceptance Criteria:** Produce a synced test video using mock inputs first; record measured duration, resolution, audio/container checks, host hardware/OS, memory use, and cost estimate. Render time target is set from repeated measurements on the named host; no pass claim without evidence. Rights checks and checkpoint recovery pass.
* **Dependencies for next phase:** Phase 4 publishing work starts only after this gate passes.

---

### 6. Phase 4: Distribution, Analytics & MVP Operational Rhythm

#### `TSK-P4-PUB-01`: YouTube-First Publishing Module
* **Subtasks:**
  - `TSK-P4-PUB-01.1`: Implement YouTube upload client with OAuth2; verify current API quota, project verification, and upload restrictions from official documentation before enabling live uploads. Record verified limits and date; otherwise keep publishing in dry-run/manual mode.
  - `TSK-P4-PUB-01.2`: Configure default upload privacy as `unlisted` for test uploads; enforce human Telegram approval with explicit target privacy choice (`unlisted`, `public`, `private`) before publishing.
  - `TSK-P4-PUB-01.3`: Prepare title and description using a validated metadata contract; pinning comments and other platform operations are deferred.
  - `TSK-P4-PUB-01.4`: Persist upload request key/session state before transmission; reconcile timeout/unknown results before retry; prevent blind duplicate upload. TikTok and other platforms are deferred.
* **Dependencies:** `TSK-P1-TG-04`, `TSK-P3-FF-05`, `TSK-P3-GATE-08`, `TSK-P1-BUD-06`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** YouTube-first upload can run in dry-run/manual mode. Live upload requires explicit approval and privacy choice, verified current platform constraints, and persisted request/session state before transmission; uncertain results are reconciled before retry; state reaches `PUBLISHED` only after confirmed remote outcome. Record the current official quota model: separate `videos.insert` and `search.list` buckets, plus the general daily bucket for other methods; no obsolete 1,600-unit upload or six-uploads/day claim.
* **Testing Requirements:** Mock upload tests for duplicate request, timeout-after-remote-success, failed upload, and readback reconciliation; live sandbox only after platform prerequisites are verified.
* **Estimated Cost Drivers:** Quota and fees TBD pending current official verification; reserve/settle applicable cost before calls.
* **Unverified Assumptions (TBD):** Current YouTube OAuth, quota, project verification, and upload behavior.
* **Rollback & Recovery:** If API upload fails, save video locally and notify admin via Telegram with direct download link.

#### `TSK-P4-ANL-02`: Telemetry, Retention Analysis & Feedback Loop (Optional Deferred Feedback)
* **Subtasks:**
  - `TSK-P4-ANL-02.1`: Build metrics ingestion worker polling YouTube Analytics API every 12 hours for published videos.
  - `TSK-P4-ANL-02.2`: Track 24-hour views, average percentage viewed (APV), like ratio, and subscriber conversion.
  - `TSK-P4-ANL-02.3`: Calculate topic category performance scores (e.g. "Map Leaks" vs "Character Lore") and calibrate the initial US 18–34 audience demographic hypothesis.
  - `TSK-P4-ANL-02.4`: Update Research Corp topic ranking weights based on retention performance.
* **Dependencies:** `TSK-P4-PUB-01`.
* **MVP vs Future:** **Future / Optional after MVP**.
* **Acceptance Criteria:** When sufficient platform data is available and API terms/access are verified, performance data links to original `topic_id`; any weight change is bounded, auditable, and reversible.
* **Testing Requirements:** Mock analytics test verifying weighting adjustment calculations.
* **Estimated Cost Drivers:** TBD; no free quota or API access is assumed.
* **Unverified Assumptions (TBD):** API availability, reporting latency, and data sufficiency.
* **Rollback & Recovery:** Retain default static heuristic weights if analytics feedback diverges.

#### `TSK-P4-OPS-03`: 7-Day MVP Production & Cost Trial
* **Subtasks:**
  - `TSK-P4-OPS-03.1`: Execute a seven-day production/cost trial using mock or dry-run publishing by default; record volume, failures, cycle time, and quality review results. Report throughput as observed data, not a fixed pass threshold.
  - `TSK-P4-OPS-03.2`: Monitor stability, reservations, settlements, actual usage, render measurements, and all seven ledger categories; disclose shared-cost allocation.
  - `TSK-P4-OPS-03.3`: Enforce budget rules from `COST_CONTROL.md`: count settled spend plus outstanding reservations toward the $1.50 rolling-24-hour, $50 calendar-month, and $0.75 per-job limits; report $0.50/video as a measured target only.
  - `TSK-P4-OPS-03.4`: Human-review produced sample artifacts; record sample count, pass rate, quality scores, and revisions. Fourteen outputs is a planning sample, not a gate condition.
  - `TSK-P4-OPS-03.5`: Deliver MVP Final Report validating unit economics and pipeline stability.
* **Dependencies:** `TSK-P4-PUB-01`, `TSK-P3-GATE-08`. Analytics feedback is not a prerequisite for the production/cost trial.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Run seven consecutive days using mock/dry-run publishing by default; record attempted/completed jobs, failures, measured per-job and aggregate spend, and recovery results. Pass only if all observed spend remains within configured caps and no unresolved crash/recovery failure remains. Video/day target is reported as measured evidence, not a prerequisite or guarantee.
* **Testing Requirements:** Trial log and ledger reconciliation; scheduler availability is reported from observation, with no unmeasured uptime guarantee.
* **Estimated Cost Drivers:** Must remain within configured job, rolling-day, and monthly caps; total trial spend is measured, not pre-assumed.
* **Unverified Assumptions (TBD):** Human reviewer availability; sustainable throughput and measured cost per video.
* **Rollback & Recovery:** Pause scheduler via `/pause` command in Telegram.

#### `TSK-P4-GATE-06`: Phase 4 Operational Gate
* **Dependencies:** `TSK-P4-PUB-01`, `TSK-P4-OPS-03`, `TSK-P1-BUD-06`.
* **Acceptance Criteria:** Seven-day production/cost report includes ledger reconciliation, budget reservations/settlements, publishing idempotency evidence, approval records, recovery outcomes, and actual throughput. Analytics data is not required; report its availability separately. Live publishing remains disabled until OAuth, quota, and privacy behavior are verified.
* **Dependencies for next phase:** Phase 5 work starts only after this gate passes or is explicitly deferred.

---

### 7. Phase 5: Babylon.js 3D Agent City (Post-MVP Expansion)

#### `TSK-P5-WEB-01`: Server-Sent Events (SSE) Real-Time Event Bus
* **Subtasks:**
  - `TSK-P5-WEB-01.1`: Implement FastAPI Server-Sent Events (SSE) route `/api/v1/events/stream` streaming records from the `event_outbox` table.
  - `TSK-P5-WEB-01.2`: Implement event publisher in job state machine dispatching `AgentCityEvent` payloads to connected SSE clients.
  - `TSK-P5-WEB-01.3`: Implement client connection registry with heartbeat ping and automatic disconnection cleanup.
* **Dependencies:** `TSK-P1-DB-02`, `TSK-P4-GATE-06`.
* **MVP vs Future:** **Future Feature (Phase 5)**.
* **Acceptance Criteria:** Web client receives backend state transitions via SSE in <100ms; backend performance unaffected if zero clients connected; native browser auto-reconnect supported.
* **Testing Requirements:** SSE load test connecting 10 concurrent subscribers while processing 5 concurrent jobs.
* **Estimated Cost Drivers:** $0.00 local network traffic.
* **Unverified Assumptions (TBD):** Memory overhead of long-lived SSE connections in single-process Uvicorn (TBD).
* **Rollback & Recovery:** Disable SSE endpoint without impacting core REST/task engine.

#### `TSK-P5-3D-02`: Babylon.js 3D City Scene & Department Buildings
* **Subtasks:**
  - `TSK-P5-3D-02.1`: Scaffold Vite + TypeScript + Babylon.js 7.x web frontend.
  - `TSK-P5-3D-02.2`: Create stylized isometric 3D city grid with 4 primary departmental buildings (HQ, Research, Production, Distribution).
  - `TSK-P5-3D-02.3`: Configure orthographic camera, soft directional lighting, and post-processing pipeline (glow, ambient occlusion).
  - `TSK-P5-3D-02.4`: Build building state indicators (LED status lights, active holograms, progress bars) tied to departmental workload.
* **Dependencies:** `TSK-P5-WEB-01`.
* **MVP vs Future:** **Future Feature (Phase 5)**.
* **Acceptance Criteria:** Scene renders at 60 FPS in modern browsers; visual building status accurately maps to live backend job queues.
* **Testing Requirements:** Playwright browser performance test asserting WebGL context stability and frame rate.
* **Estimated Cost Drivers:** Client-side GPU rendering ($0.00 server cost).
* **Unverified Assumptions (TBD):** 3D model asset bundle size and initial load time (TBD: optimize assets under 15MB).
* **Rollback & Recovery:** Revert to 2D administrative dashboard.

#### `TSK-P5-3D-03`: 3D Autonomous Agent Avatars & Event Binding
* **Subtasks:**
  - `TSK-P5-3D-03.1`: Create low-poly character models for departmental agents (Researchers, Writers, Voice Engineers, Directors).
  - `TSK-P5-3D-03.2`: Implement state-driven navigation mesh where agents physically walk between buildings when jobs transition departments.
  - `TSK-P5-3D-03.3`: Bind agent character animations (typing, analyzing, carrying tapes, celebrating) strictly to verified backend events.
  - `TSK-P5-3D-03.4`: Implement click-to-inspect modal displaying current job details, script preview, and token cost of clicked agent.
* **Dependencies:** `TSK-P5-3D-02`.
* **MVP vs Future:** **Future Feature (Phase 5)**.
* **Acceptance Criteria:** Every agent movement is 100% grounded in a real backend event; zero decorative fake animations; clicking an agent displays accurate live job data.
* **Testing Requirements:** End-to-end integration test verifying that triggering a mock job in backend moves the designated 3D character across the screen.
* **Estimated Cost Drivers:** $0.00.
* **Unverified Assumptions (TBD):** Animation pathfinding overhead in Babylon.js when multiple jobs run simultaneously (TBD).
* **Rollback & Recovery:** Hide agent avatars and retain static building status boards.

#### `TSK-P5-GATE-04`: Phase 5 Visualization Gate
* **Dependencies:** `TSK-P5-WEB-01`, `TSK-P5-3D-02`, `TSK-P5-3D-03`.
* **Acceptance Criteria:** Recorded backend state transitions produce matching client states; idle backend produces no active avatar movement; reconnect and stale-event behavior are demonstrated.


### 8. Phase entry and exit criteria (authoritative)

| Phase | Entry | Exit (all measurable) |
|---|---|---|
| 0 | Merged blueprint baseline exists. | Nine documents consistent; task IDs unique, dependencies resolve and graph acyclic; unresolved external facts explicitly marked; no approval claim while critical blockers remain. |
| 1 | Phase 0 gate passes; Windows host and `DATA_ROOT` selected. | `TSK-P1-GATE-08`: durable queue, dispatcher/dependency/capacity checks, single claims, isolated worker lifecycle, exception/timeout/shutdown behavior, reservations/settlements, verified backup and bounded recovery all pass Windows evidence; mock review ends in `APPROVED`, never `PUBLISHING`. |
| 2 | Phase 1 exit gate passes. | `TSK-P2-GATE-07`: one connector plus manual intake works; ten fixture-backed valid pitches; evidence supports every factual claim; unresolved critical claims and rights-ineligible sources are blocked. |
| 3 | Phase 2 exit gate passes; provider/TTS/STT/FFmpeg facts and costs verified. | `TSK-P3-GATE-08`: complete artifact passes technical QC, media rights and checkpoint validation; repeat Windows measurements include OS/hardware/settings/time/memory; voice-quality and STT accuracy/timing evidence recorded. |
| 4 | Phase 3 exit gate passes; OAuth and current YouTube constraints verified before live publishing. | `TSK-P4-GATE-06`: QC + human approval + explicit privacy + verified publishing outcome; resumable upload reconciliation, no blind retry, seven-day ledger/stability report within $0.75/job, $1.50 rolling 24h and $50/month production caps. Analytics latency is reported separately. Two quality videos/day is a benchmark only. |
| 5 | Phase 4 gate passes and production pipeline is functional. | `TSK-P5-GATE-04`: backend events map to correct city states, idle means no activity, stale/reconnect behavior validated; no fabricated animation. |
