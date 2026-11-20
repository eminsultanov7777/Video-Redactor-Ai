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
* **Acceptance Criteria:** All 9 core Markdown documents authored, cross-linked with valid relative Markdown links, checked for internal consistency, and adhering to all project constraints. Cross-document links resolve. The critical commercial-use rights blocker for intended monetized GTA VI material is recorded as **OPEN**. Phase 0 approval covers technical architecture only; it does not resolve that blocker and grants no copyright, licence or commercial permission.
* **Testing Requirements:** Documentation review for circular dependencies, missing constraints, and contradiction checks.
* **Estimated Cost Drivers:** $0.00 (Zero API cost).
* **Unverified Assumptions (TBD):** Assumption that SQLite WAL mode will sustain concurrent writes of 4 workers without thread lock bottlenecks (TBD — benchmark in P1).
* **Rollback & Recovery:** Revert Git commit to previous revision if architectural parameters are rejected.

#### `TSK-P0-GATE-02`: Phase 0 Blueprint Gate
* **Dependencies:** `TSK-P0-ARCH-01`.
* **Acceptance Criteria:** All nine blueprint documents exist; task IDs are unique; every dependency resolves; graph is acyclic; each phase has measurable entry/exit criteria; ownership boundaries are documented; external facts carry source/date/status/consequence; no critical blocker is hidden or treated as resolved. The commercial rights blocker remains **OPEN** after this gate and is enforced downstream: `TSK-P2-MED-04` / `TSK-P3-AST-09` block rendering of Rockstar or commercially uncleared assets, commercial GTA VI production stays blocked, and the Phase 4 entry criterion plus `TSK-P4-PUB-01` block live publishing of GTA VI material until a documented rights basis covers the intended use. Passing this gate permits only restricted Phase 1 engineering with synthetic/mock data and grants no commercial permission.
* **Dependencies for next phase:** Phase 1 work starts only after this gate passes (`TSK-P1-ENG-01` depends on it; all other Phase 1 tasks depend transitively on `TSK-P1-ENG-01`).

---

### 3. Phase 1: Core Engine & Deterministic Foundation

#### `TSK-P1-ENG-01`: Project Repository & Environment Scaffolding
* **Subtasks:**
  - `TSK-P1-ENG-01.1`: Pin Python 3.13 with `uv` and create the virtual environment and project structure (`src/`, `tests/`, `config/`, `skills/`; mutable `storage/` remains under `DATA_ROOT`). Python 3.11 and 3.12 remain supported by the declared `>=3.11,<3.14` range.
  - `TSK-P1-ENG-01.2`: Configure `pyproject.toml` with pinned core dependencies (FastAPI, Uvicorn, Pydantic v2, SQLAlchemy 2.0, aiosqlite, python-dotenv, filelock).
  - `TSK-P1-ENG-01.3`: Implement deterministic configuration loader using environment variables and Pydantic `BaseSettings`.
* **Dependencies:** `TSK-P0-GATE-02`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** `pytest` runs cleanly; the required host qualification rejects unsupported Python runtimes and records version/executable; settings load with strict validation, and required host limits are rejected when missing, non-positive or unbounded (fail closed); directory structure matches the code/runtime separation in `ARCHITECTURE.md`.
* **Testing Requirements:** Unit test verifying configuration validation and path resolution.
* **Estimated Cost Drivers:** $0.00.
* **Unverified Assumptions (TBD):** None.
* **Rollback & Recovery:** Delete virtual environment and reset branch.

#### `TSK-P1-HOST-10`: Windows Host Runtime Provisioning & Qualification
* **Scope:** Document and qualify the actual Windows 11 host, local NTFS `DATA_ROOT` outside OneDrive/repository/network shares, free-space floor, Python runtime, FFmpeg/ffprobe build and fonts/libass support, selected TTS/STT prerequisites, and startup checks. Keep the repository and shared `skills/` tree locally available; fail startup rather than use OneDrive Files On-Demand placeholders.
* **Dependencies:** `TSK-P1-ENG-01`, `TSK-P1-FS-03`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** A repeatable host checklist records OS/build, CPU/RAM/GPU, disk, paths, tool versions/build flags, subtitle fonts and libass support. Startup fails clearly for invalid storage, missing tools/fonts, or unavailable skills. Long-form timeout and disk-space thresholds are based on host measurements and are bounded/configurable. Required host limits fail closed (ARCHITECTURE §3.1; TESTING §6.14(d)): missing or invalid global limits refuse startup, and missing or invalid profile limits disable dispatch for that profile; no unmeasured numeric default is introduced.
* **Testing Requirements:** Windows host smoke evidence for path/free-space checks, process-tree containment, FFmpeg subtitle render, and local skill loading.
* **Estimated Cost Drivers:** Local host and storage; no service price assumed.
* **Unverified Assumptions (TBD):** Host capacity and Long-form resource/time ceilings until measured.
* **Rollback & Recovery:** Disable production dispatch until host qualification passes; retain data and checkpoints.

#### `TSK-P1-DB-02`: Database Schema, SQLite WAL, Event Outbox & State Machine Engine
* **Subtasks:**
  - `TSK-P1-DB-02.1`: Define SQLAlchemy 2.0 schema for `topics`, `jobs`, `tasks`, `cost_ledger` with format/stage/package/deliverable attribution, generated `assets`, reusable `media_assets`, `asset_usage`, `claims`, versioned ResearchPackages with many-to-many source/claim/evidence joins, human-approved ContentPlans/deliverables, `event_outbox`, profile versions, and revision/checkpoint records. ResearchPackage and ContentPlan versions carry `status` (`DRAFT`, `APPROVED`, `STALE`, `SUPERSEDED`, `REVOKED`), `status_reason`, `status_version` and approver fields; jobs pin `research_package_id`, `package_version`, `content_plan_id`, `plan_version` and `deliverable_id` through composite `(id, version)` foreign keys; jobs also carry `held_from_state`, `hold_reason`, `recovering_from_state` and workspace lifecycle timestamps; a partial unique index allows one non-terminal job per deliverable; `event_outbox` is append-only with separate `outbox_delivery` (ARCHITECTURE §2.4 schema rules).
  - `TSK-P1-DB-02.2`: Configure SQLite connection factory with WAL mode (strictly enforcing single-writer serialization and same-host local execution), foreign keys, and 10-second busy timeout pragmas.
  - `TSK-P1-DB-02.3`: Implement canonical finite state machine (FSM) transitions for jobs (`DRAFT_QUEUED`, `RESEARCHING`, `SCRIPTING`, `VOICING`, `CAPTIONING`, `ASSET_SELECTION`, `RENDERING`, `METADATA`, `QC`, `PENDING_REVIEW`, `APPROVED`, `PUBLISHING`, `PUBLISHED`, `PUBLISH_VERIFICATION_REQUIRED`, `REVISION_REQUESTED`, `REJECTED`, `CANCELLED`, `FAILED`, `RECOVERING`, `HOLD_BUDGET_EXCEEDED`, `HOLD_ELIGIBILITY_REVIEW`); `PENDING_REVIEW` is reachable only after QC passes and all review artifacts are ready. Derive the implementation transition table from the authoritative **Allowed outgoing transitions** in ARCHITECTURE §2.4 and test it against the documented incoming/outgoing matrix, including conditional hold returns; do not maintain a conflicting transition source. Implement the ResearchPackage/ContentPlan status register and the single production admission and eligibility guard (ARCHITECTURE §2.4): jobs are created only by the admission transaction from a deliverable of an `APPROVED` plan whose pinned package is `APPROVED` and fresh; the guard runs inside the same `BEGIN IMMEDIATE` transaction as admission, every stage transition through `QC`, the approval callback and the Publisher claim; `RESEARCHING` is a no-paid-call evidence-binding step; failure moves the job to `HOLD_ELIGIBILITY_REVIEW`. Revision type selects the earliest affected stage. `APPROVED` does not imply publishing and only Phase 4 publisher may enter `PUBLISHING`. Define task states (`PENDING`, `RUNNING`, `COMPLETED`, `FAILED`, `SKIPPED`, `CANCELLED`).
  - `TSK-P1-DB-02.4`: Implement Alembic migration harness for forward and backward schema changes, with Alembic added as a pinned dependency. Startup refuses a schema that is not at head; only migration `0001` runs without a prior verified backup (ARCHITECTURE §2.2 migration policy).
  - `TSK-P1-DB-02.5`: Implement recovery transition primitives used by `TSK-P1-REC-11`: the compare-and-set that increments `recovery_attempts` and moves an interrupted job to `RECOVERING` (recording `recovering_from_state`) or to `FAILED (recovery_limit_exceeded)` against the configured `MAX_RECOVERY_ATTEMPTS`, and the `PUBLISHING → PUBLISH_VERIFICATION_REQUIRED` transition. The startup/in-run sweep and checkpoint validation belong to `TSK-P1-REC-11`.
  - `TSK-P1-DB-02.6`: Implement Event Outbox writer persisting immutable `AgentCityEvent` records to SQLite `event_outbox` table for all state transitions (real-time SSE streaming deferred to Phase 5).
  - `TSK-P1-DB-02.7`: Implement the `JobStateSource` port and its database adapter for workspace lifecycle integration (ARCHITECTURE §3.2 rule 5): replace the caller-supplied `job_state` argument of `WorkspaceManager.cleanup_workspace` and `archive_workspace` with the port, read the committed state, refuse non-terminal jobs, and record `workspace_cleaned_at`/`workspace_archived_at` by compare-and-set after the filesystem operation. Use one shared definition of the terminal states; neither `src/db` nor `src/runtime/workspace.py` imports the other.
* **Dependencies:** `TSK-P1-ENG-01`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** SQLite operates in WAL mode with single-writer serialization and same-host guarantees; invalid state transitions raise `InvalidStateTransitionError`; recovery primitives enforce the configured attempt ceiling; terminal states are immutable; all transitions append to the append-only `event_outbox`. Implementation and automated tests use temporary `DATA_ROOT` folders and synthetic records; evidence on the qualified host `DATA_ROOT` is collected by `TSK-P1-GATE-08`, which depends on `TSK-P1-HOST-10`. No job can be created from a `DRAFT`, `STALE`, `SUPERSEDED` or `REVOKED` plan, or from a plan whose pinned package is not `APPROVED` or has passed its freshness expiry; a plan/package status change made concurrently with a stage transition is never lost (one of the two compare-and-set writes wins and the guard sees the committed status).
* **Testing Requirements:** Concurrency unit tests firing 20 concurrent transactions to verify zero `SQLITE_BUSY` errors, plus the cross-process and deferred-`BEGIN` negative-control cases in TESTING §6.2; table-driven transition tests against the ARCHITECTURE §2.4 outgoing column; outbox immutability; migration upgrade/downgrade on a temporary database; admission/eligibility fixtures from TESTING §6.21 using synthetic package/plan rows.
* **Estimated Cost Drivers:** $0.00.
* **Unverified Assumptions (TBD):** SQLite concurrency limits on high-frequency ledger writes under single-writer serialization (TBD).
* **Rollback & Recovery:** Run Alembic downgrade migration (`alembic downgrade -1`).

#### `TSK-P1-FS-03`: Application-Level Isolated Workspace & File Staging Manager
* **Subtasks:**
  - `TSK-P1-FS-03.1`: Implement `WorkspaceManager` class creating ephemeral folders `storage/workspaces/{job_id}/` with application-level path traversal validation (hardened OS containerization deferred).
  - `TSK-P1-FS-03.2`: Implement Windows-safe staged writes in the same directory with correct output extension, flush/fsync, validation, `os.replace`, bounded locked-target retries and preserved verified temp output on failure; never use `os.rename` for replacement.
  - `TSK-P1-FS-03.3`: Implement read-only mount simulator for `storage/shared/` preventing worker write operations.
  - `TSK-P1-FS-03.4`: Implement workspace cleanup and archiving routine on job completion or failure.
* **Dependencies:** `TSK-P1-ENG-01`, `TSK-P1-CHK-07`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Windows path normalization and traversal attempts are rejected; writes stay within the job workspace; writes use same-volume staging, correct media suffix, fsync/verify/replace, and bounded sharing-violation retry; cleanup preserves verified checkpoints, final outputs, logs, and manifests.
* **Testing Requirements:** Security unit test verifying directory traversal attacks (`../../`) are blocked and raise `SecurityException`.
* **Estimated Cost Drivers:** Local disk I/O only ($0.00).
* **Unverified Assumptions (TBD):** Windows file lock behavior during rapid rename operations (TBD).
* **Rollback & Recovery:** Roll back the implementation without deleting archived workspaces. Remove only explicitly identified, unarchived development/test workspaces after confirming ownership and recovery-artifact status; production archive deletion belongs to a separately configured retention pass.

#### `TSK-P1-TG-04`: Telegram Bot Control & Review Gateway
* **Subtasks:**
  - `TSK-P1-TG-04.1`: Implement Telegram Bot listener using `python-telegram-bot` (long polling in development, webhook ready).
  - `TSK-P1-TG-04.2`: Restrict bot access strictly to whitelisted `ADMIN_TELEGRAM_USER_ID`.
  - `TSK-P1-TG-04.3`: Implement `/status`, `/queue`, and `/budget` administrative commands.
  - `TSK-P1-TG-04.4`: Implement interactive review card with preview and inline keyboard: `[ Approve ]` prompts for explicit privacy (`unlisted`, `public`, `private`); `[ Request Revision ]` records one of `metadata_only`, `thumbnail_only`, `rerender`, `chapter_specific`, `script_revision` plus notes; `[ Reject & Archive ]`. Publishing is separate Phase 4 work.
  - `TSK-P1-TG-04.5`: Implement authorized callbacks for ContentPlan/ResearchPackage approval, revocation and freshness exception, and for resolving `HOLD_ELIGIBILITY_REVIEW` (re-verify, rebind to a newly approved version, or cancel); every callback is a compare-and-set on `status_version`/`state_version`, and stale or duplicate callbacks are no-ops.
* **Dependencies:** `TSK-P1-DB-02`, `TSK-P1-DSP-05`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Unauthenticated users receive no protected status or review data; admin receives preview, script, QC report, cost, metadata, chapters when relevant, thumbnail candidate, and action buttons before approval. Privacy choice transitions `PENDING_REVIEW` to `APPROVED` only. Phase 4 publisher alone may transition an approved job to `PUBLISHING`.
* **Testing Requirements:** Mock Telegram API test verifying callback query routing and payload validation.
* **Estimated Cost Drivers:** No assumed fee; Telegram limits, delivery behavior, and any applicable terms remain TBD until verified.
* **Unverified Assumptions (TBD):** Review artifact size and delivery constraints.
* **Rollback & Recovery:** Disable bot runner; fall back to local CLI review command (`python -m src.cli.review`).

#### `TSK-P1-DSP-05`: Dispatcher & Worker Lifecycle
* **Subtasks:** Receive ready jobs; check stage dependencies and worker capacity; select the registered execution path; atomically claim eligible work and prevent duplicate execution; schedule Shorts/Long-form fairly around the shared heavy-media slot; create bounded worker tasks; enforce legal state transitions; persist attempts and outcomes; handle success, exceptions and timeouts per job; cancel/join process trees on shutdown; recover abandoned claims at startup and during runtime after worker loss. DSP-05 owns the policy for an incomplete workspace found when a job is claimed: it never deletes or repairs the workspace automatically, moves the job to `FAILED (workspace_incomplete)` with an operator alert, and follows the incomplete-workspace procedure in HOST_QUALIFICATION.md.
* **Dependencies:** `TSK-P1-DB-02`, `TSK-P1-FS-03`, `TSK-P1-CHK-07`, `TSK-P1-REC-11`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Deterministic mock jobs prove dependency gating, capacity limits, path selection, single claims, success/failure/timeout isolation, graceful shutdown and restart recovery; one job exception does not cancel other workers or Telegram polling; no orphan child process remains; only checkpoint-valid work resumes.
* **Testing Requirements:** Mock lifecycle tests for duplicate claims, cancellation, crash, and recovery.
* **Estimated Cost Drivers:** Local compute only.
* **Unverified Assumptions (TBD):** Worker concurrency and host resource limits.
* **Rollback & Recovery:** Stop dispatcher; preserve database and checkpoint manifest; resume after reconciliation.

#### `TSK-P1-BUD-06`: Budget Governor, Reservations & Circuit Breakers
* **Subtasks:** Atomically reserve estimated cost before any paid request; reject requests when reservation would exceed finite format-specific per-job or shared rolling 24-hour/calendar-month caps; settle actual cost after response and release unused reservation; attribute each record by `content_format`, `production_stage`, `research_package_id`, and `deliverable_id`; charge shared research actual once; record failed/rejected/abandoned outcomes; keep developer subscriptions outside production caps; freeze new paid work on cap breach. Package-level research reservations (C1) require a `DRAFT` or `APPROVED` package and no job; every production reservation (C2–C8) runs the eligibility guard in the same transaction and is refused unless the job's pinned plan and package are `APPROVED` and fresh.
* **Dependencies:** `TSK-P1-DB-02`, `TSK-P1-DSP-05`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Concurrent reservation tests prove aggregate outstanding reservations plus actual spend never exceed each applicable cap; Shorts use the proposed $0.75/job cap and $0.50 empirical target; Long-form calls are blocked until a finite approved job cap is configured; $1.50 rolling-day and $50 monthly caps are shared. Settlement is idempotent; failed/unknown-cost calls retain a conservative reservation; package costs are recorded once and allocations are non-additive; developer spend is separately reported. A production reservation for a job whose plan or package is not `APPROVED` and fresh is refused, including when the status changes between admission and the request.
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
* **Subtasks:** Define backup artifact format and destination; create consistent SQLite backups without copying an unsafe live database state; retain dated backups per configurable policy; validate integrity and rehearse restore to a separate database; reconcile jobs, cost ledger, and outstanding reservations before service resumes; copy verified encrypted backups to the approved off-device destination and verify the copy.
* **Dependencies:** `TSK-P1-DB-02`, `TSK-P1-CHK-07`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** A backup is restored to a separate Windows-host database; SQLite integrity and schema checks pass; sample jobs, manifests, settled costs, and reservations reconcile. Use the canonical configurable rotation policy: 7 daily, 4 weekly and 6 monthly verified backups, plus encrypted off-device copy; destination, access control, cadence, recovery-point and recovery-time objectives are set before production and restore is rehearsed monthly.
* **Testing Requirements:** Backup/restore rehearsal with active and settled fixture records; corrupted backup rejection.
* **Estimated Cost Drivers:** Local storage; capacity TBD.
* **Unverified Assumptions (TBD):** Off-device destination and recovery-point/time objective; set before production. Retention policy is 7 daily, 4 weekly and 6 monthly.
* **Rollback & Recovery:** Keep source database and prior backup immutable until restored copy is validated.

#### `TSK-P1-REC-11`: Durable Recovery Integration
* **Scope:** Implement the startup recovery sweep (ARCHITECTURE §2.2.1) and the in-run recovery path used after worker loss. It runs only while the single-instance lock is held, after host qualification and logging and before any supervisor or dispatcher starts. It is an asynchronous startup step, because the database driver is asynchronous; automated tests inject a fake host qualifier so recovery can be exercised without a qualified host. It verifies that recorded children are absent without killing by PID, marks interrupted tasks `FAILED (interrupted_by_restart)`, uses the `TSK-P1-DB-02.5` primitives, validates checkpoints outside any write transaction using `TSK-P1-CHK-07` manifests, deletes only unverified staged files, resumes `recovering_from_state`, and reconciles workspace `ARCHIVED` manifests that lack a database record.
* **Dependencies:** `TSK-P1-DB-02`, `TSK-P1-CHK-07`, `TSK-P1-FS-03`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Startup and in-run recovery detect interrupted work and recover only within the configured attempt ceiling; attempts increment before work resumes; `PUBLISHING` is never retried; verified staged outputs and valid checkpoints are preserved; no process is terminated by PID tree or image name; recovery never runs without the lock.
* **Testing Requirements:** TESTING §6.4 and §6.5 on temporary roots with a fake renderer; the §2.2.1 classification table; verified-staged temp preservation; archive manifest reconciliation.
* **Estimated Cost Drivers:** $0.00.
* **Unverified Assumptions (TBD):** Recovery duration with large Long-form workspaces until measured on the qualified host.
* **Rollback & Recovery:** Disable automatic resume and leave interrupted jobs in `RECOVERING` for human review; never delete workspaces or checkpoints.

#### `TSK-P1-GATE-08`: Phase 1 Exit Gate
* **Dependencies:** `TSK-P1-ENG-01`, `TSK-P1-DB-02`, `TSK-P1-FS-03`, `TSK-P1-TG-04`, `TSK-P1-DSP-05`, `TSK-P1-BUD-06`, `TSK-P1-CHK-07`, `TSK-P1-BCK-09`, `TSK-P1-HOST-10`, `TSK-P1-REC-11`.
* **Acceptance Criteria:** Evidence package shows mock job, admitted only from a synthetic `APPROVED` plan and fresh `APPROVED` package, completes through QC-mocked `PENDING_REVIEW` and `APPROVED`; no publish state is entered; admission from unapproved, stale, superseded or revoked fixtures is refused and mid-pipeline revocation moves the job to `HOLD_ELIGIBILITY_REVIEW` with no further paid reservation (TESTING §6.21); concurrent format/shared budget boundary tests pass; startup and in-run recovery/checkpoint tests pass; Windows process trees are cleaned; host runtime and off-device backup path are qualified; artifacts remain in approved locations.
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
  - `TSK-P2-DEDUP-03.3`: Implement deterministic scoring only from available, permitted and persisted signals (source authority, freshness/age, recurrence and keyword relevance); upvotes/comment velocity require a separately gated connector that supplies those fields.
  - `TSK-P2-DEDUP-03.4`: Output deduplicated candidate-topic records to SQLite `topics` table; the pitch task alone creates validated `TopicPitch` records.
* **Dependencies:** `TSK-P2-KB-01`, `TSK-P2-SCR-02`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Duplicate seeded inputs resolve to one candidate; scoring is deterministic; output is not considered an approved pitch until claim verification and pitch validation pass.
* **Testing Requirements:** Unit test feeding 10 duplicate test posts with varying wording; assert 1 passes and 9 are discarded.
* **Estimated Cost Drivers:** $0.00 (Deterministic hashing and set operations).
* **Unverified Assumptions (TBD):** Jaccard token overlap threshold tuning for viral rumor rephrasings (TBD).
* **Rollback & Recovery:** Clear cache table in database.

#### `TSK-P2-MED-04`: Reusable Media Assets & Rights Registry
* **Subtasks:**
  - `TSK-P2-MED-04.1`: Create reusable asset-level `media_assets` schema (`media_id`, asset path/checksum, source URL and source timestamps, creator/rights holder, asset owner, rights basis, permission evidence, allowed platforms, commercial-use status, expiration/restrictions, reviewer and review timestamp); create `asset_usage` for job/deliverable/timeline use rather than job-owned rights records.
  - `TSK-P2-MED-04.2`: Implement media intake pipeline prioritizing user-owned original gameplay recordings and licensed/permitted material. (Explicitly prohibit any reliance on clip length <4s, zoom, overlays, or subtitles as automated fair-use justifications).
  - `TSK-P2-MED-04.3`: Configure pre-launch content strategy (tracking official trailer/press announcements by source URL, lore analysis, and hoax debunking; media reuse remains gated by rights); define launch-week coverage workflow for rapid intake; define post-launch workflow (ingesting user-owned original gameplay recordings following the November 19, 2026 release). **Launch readiness invariant:** the full automated production system is NOT guaranteed to be operational by November 19, 2026 — manual fallback workflows must be documented for each sub-pipeline.
  - `TSK-P2-MED-04.4`: Implement rights-validation gate ensuring no asset is passed to a renderer without an active, verified registry entry.
* **Dependencies:** `TSK-P1-DB-02`, `TSK-P1-FS-03`, `TSK-P1-GATE-08`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Every reusable asset has a record including source/creator, asset owner, rights basis, permission evidence, allowed platforms, commercial-use status, expiry/restrictions, reviewer and reviewed-at timestamp. Each use is recorded separately. Unverified or commercially uncertain Rockstar/third-party assets receive `RIGHTS_REVIEW_REQUIRED` and are blocked from rendering/publishing. Recording the gameplay is not treated as automatic clearance of underlying IP; no clip-length, zoom, overlay or subtitle fair-use assumption is accepted.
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

#### `TSK-P2-GLS-10`: GTA VI Terminology Glossary
* **Scope:** Maintain a small, versioned glossary from approved official references for names, places, organizations, and recurring terms; validators flag mismatches for human resolution and never silently rewrite factual claims.
* **Dependencies:** `TSK-P2-KB-01`, `TSK-P2-VER-05`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Fixture scripts with misspellings and conflicting terminology are flagged with glossary version and evidence; current terms remain traceable to sources.
* **Testing Requirements:** Deterministic matching fixtures, including aliases and false-positive cases.
* **Estimated Cost Drivers:** Local SQLite/Python only.
* **Unverified Assumptions (TBD):** Initial glossary coverage.
* **Rollback & Recovery:** Restore prior versioned glossary snapshot.

#### `TSK-P2-RPK-08`: Versioned ResearchPackage & Evidence Graph
* **Scope:** Create reusable `ResearchPackage` revisions containing source URL, retrieval timestamp, normalized content hash, permitted snapshot location, source timestamps/locators, atomic claims, supporting evidence, verification status, rights references, freshness TTL, and provenance. Use many-to-many `research_package_sources`, `research_package_claims`, and claim-evidence relationships. Preserve superseded versions rather than overwrite evidence.
* **Dependencies:** `TSK-P2-SCR-02`, `TSK-P2-VER-05`, `TSK-P2-MED-04`, `TSK-P1-DB-02`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Packages follow the ARCHITECTURE §2.4 status register (`DRAFT`, `APPROVED`, `STALE`, `SUPERSEDED`, `REVOKED`); approval requires verification with no unresolved critical claim; TTL expiry, changed source hash or invalidated claim marks the package `STALE` and cascades dependent plans to `STALE` in the same transaction; revocation cascades plans to `REVOKED`. Each fact in a package traces to one or more source locators and verification records; stale packages require refresh (new version) or a recorded human freshness exception; snapshot storage observes source terms and retention; the same approved package ID/version can feed multiple deliverables. Shared research spend is booked once and allocated transparently, not recharged as actual spend.
* **Testing Requirements:** Versioning, many-to-many joins, changed-source hash, stale TTL, status transitions and plan cascade, evidence traceability, rights reference and shared-cost attribution fixtures.
* **Estimated Cost Drivers:** Research intake and any approved paid research calls, reserved once per package; unverified costs block paid work.
* **Unverified Assumptions (TBD):** Source snapshot retention/rights and freshness TTL values per source.
* **Rollback & Recovery:** Retain prior immutable package version and source snapshots; mark invalid versions superseded.

#### `TSK-P2-PLAN-09`: Human-Approved ContentPlan & Deliverable Fan-Out
* **Scope:** Build a `ContentPlan` from one approved ResearchPackage with multiple independent deliverables, each specifying format, angle, intended audience value, hook/title concept and source/claim set. Require human approval of the plan before production jobs are created.
* **Dependencies:** `TSK-P2-RPK-08`, `TSK-P2-PIT-06`, `TSK-P2-GLS-10`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** One plan can include one Long-form deliverable and several distinct Shorts. Deliverables have differentiated narrative purpose and no near-duplicate hook/script acceptance; package research and cost are reused by reference. Plans follow the ARCHITECTURE §2.4 status register; only an `APPROVED` plan whose pinned package is `APPROVED` and fresh can admit production jobs (via the `TSK-P1-DB-02.3` admission guard). A plan revision marks the current version `STALE` immediately and creates a new `DRAFT` version; downstream jobs stay in `HOLD_ELIGIBILITY_REVIEW` until re-approval or rebind.
* **Testing Requirements:** Multi-deliverable fixture, human approval/rejection, duplicate-angle rejection, one-time shared research cost accounting, and TESTING §6.21 admission/revision/revocation fixtures with real package/plan records.
* **Estimated Cost Drivers:** Deterministic planning; any paid generation is reserved and attributed to the package or deliverable exactly once.
* **Unverified Assumptions (TBD):** Human reviewer criteria for sufficient differentiation.
* **Rollback & Recovery:** Revoke plan approval by version and retain prior decisions; do not delete package evidence.

#### `TSK-P2-GATE-07`: Phase 2 Exit Gate
* **Dependencies:** `TSK-P2-KB-01`, `TSK-P2-SCR-02`, `TSK-P2-DEDUP-03`, `TSK-P2-MED-04`, `TSK-P2-VER-05`, `TSK-P2-PIT-06`, `TSK-P2-GLS-10`, `TSK-P2-RPK-08`, `TSK-P2-PLAN-09`.
* **Acceptance Criteria:** Evidence package contains ten fixture-backed valid pitches and approved ContentPlans; every package is versioned, fresh or explicitly excepted, package/plan status transitions and the admission guard pass TESTING §6.21 with real Phase 2 records, claims are evidence-linked or marked speculation, duplicates are rejected, and rights validation blocks unverified assets.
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
  - `TSK-P3-SCR-02.1`: Author `skills/v1/script_short.yaml` against `shorts_v1`; duration and narration pacing are configurable editorial targets, not platform limits.
  - `TSK-P3-SCR-02.2`: Generate hooks and structured scenes using claim IDs, approved package evidence and rights-eligible asset references; validator checks duplication against sibling deliverables.
  - `TSK-P3-SCR-02.3`: Implement deterministic schema, claim-ID, format-specific structure and pacing validation from the selected profile.
* **Dependencies:** `TSK-P3-RTR-01`, `TSK-P2-PLAN-09`, `TSK-P2-GATE-07`, `TSK-P3-FMT-06`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Every factual statement has claim IDs from the approved ResearchPackage; scripts fit the configurable selected profile and are distinct deliverables. Automated checks do not claim factual accuracy; human review remains required.
* **Testing Requirements:** Format fixture validation, package claim linkage, and sibling hook/script similarity fixtures.
* **Estimated Cost Drivers:** TBD until the selected model and current price are verified; paid calls are blocked until then.
* **Unverified Assumptions (TBD):** Viewer retention impact of deterministic pacing rules (TBD).
* **Rollback & Recovery:** Roll back skill definition YAML to previous version.

#### `TSK-P3-FMT-06`: First-Class Shorts and Long-form Profiles
* **Scope:** Define versioned `shorts_v1` (9:16) and `longform_v1` (16:9) profiles, each specifying resolution, configurable duration target, script structure, narration pacing, subtitle layout/safe zones, audio settings, FPS/encoding policy, thumbnail requirements, metadata, QC thresholds, finite cost ceilings and stage timeouts. Keep technical Shorts eligibility separate from editorial targets; duration targets remain configurable/TBD and 58 seconds is not a platform ceiling.
* **Dependencies:** `TSK-P1-DB-02`, `TSK-P1-HOST-10`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Both profiles load from versioned configuration and validate all required fields; jobs and ledgers persist the profile version; values are bounded. Profile-specific output settings are available to scripting, captions, render, QC and publishing.
* **Testing Requirements:** Profile schema, missing/invalid field, configurable duration and 9:16/16:9 fixtures.
* **Estimated Cost Drivers:** Local config only; profile caps/timeout values TBD after benchmarks.
* **Unverified Assumptions (TBD):** Editorial durations, target frame rates and per-format thresholds until human selection and Windows benchmark.
* **Rollback & Recovery:** Pin jobs to immutable profile versions; restore prior version without mutating in-flight jobs.

#### `TSK-P3-CAP-07`: Canonical Caption Builder
* **Scope:** Build UTF-8 caption data and ASS subtitles from authoritative script text aligned to STT timing. STT is used for timing and pronunciation verification only; it must not replace known script text. Support line breaking, profile safe zones/styles, optional word highlighting, timing validation and chapter markers.
* **Dependencies:** `TSK-P3-SCR-02`, `TSK-P3-LNG-13`, `TSK-P3-AUD-03`, `TSK-P3-FMT-06`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Caption text matches script exactly after normalization; timings cover all spoken words within configured tolerance; ASS passes a render fixture with configured fonts/libass. Pronunciation discrepancies are flagged for human correction.
* **Testing Requirements:** Alignment drift, punctuation/case preservation, line length, safe-zone and ASS output fixtures for both profiles.
* **Estimated Cost Drivers:** Local processing; STT is separately categorized and budgeted.
* **Unverified Assumptions (TBD):** Timing tolerance and readability thresholds until review.
* **Rollback & Recovery:** Rebuild only captions when script, voice, timing or profile input hashes change.

#### `TSK-P3-AST-09`: Asset Selector & Timeline Builder
* **Scope:** Select eligible reusable assets from `media_assets` and build a timed visual timeline from script scenes. Register each use in `asset_usage`; support rights-approved no-media fallback and deterministic original graphics. Every timeline interval must have visual coverage or an explicit approved fallback.
* **Dependencies:** `TSK-P2-MED-04`, `TSK-P3-SCR-02`, `TSK-P3-FMT-06`, `TSK-P3-GFX-10`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Every selected asset has active commercial/platform rights eligibility and review evidence. Timeline fully covers output duration or marks a human-approved no-media scene; invalid, expired or missing assets block rendering.
* **Testing Requirements:** Rights, expiry, platform mismatch, coverage gap, fallback approval and timeline overlap fixtures.
* **Estimated Cost Drivers:** Local media operations/storage; no additional renderer.
* **Unverified Assumptions (TBD):** Proxy disk requirements and asset library capacity.
* **Rollback & Recovery:** Rebuild timeline without changing source asset records; preserve valid asset-use and timeline checkpoints.

#### `TSK-P3-GFX-10`: Original Graphics Library
* **Scope:** Create reusable, original title cards, maps/labels and callouts with deterministic Python/Pillow where practical; use only project-created or rights-approved font and graphic assets.
* **Dependencies:** `TSK-P1-ENG-01`, `TSK-P1-HOST-10`, `TSK-P2-MED-04`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Graphics are deterministic from versioned inputs, profile-safe, attributed/licensed in the asset registry and can be rendered by FFmpeg without introducing another renderer.
* **Testing Requirements:** Golden-image, Unicode/font availability and safe-zone fixtures on Windows.
* **Estimated Cost Drivers:** Local CPU and storage only.
* **Unverified Assumptions (TBD):** Approved font family and coverage.
* **Rollback & Recovery:** Keep versioned graphics inputs and regenerate derived images.

#### `TSK-P3-LNG-13`: Dedicated Long-form Script Skill
* **Scope:** Add `skills/v1/script_longform.yaml` for outline, cold open, chapters/segments, narrative development, recap/conclusion, claim IDs and chapter timestamps.
* **Dependencies:** `TSK-P2-PLAN-09`, `TSK-P3-FMT-06`, `TSK-P3-RTR-01`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Long-form outline, chapters and factual statements validate against package claim IDs and selected profile; chapter timestamps are derived from final segment durations.
* **Testing Requirements:** Long-form outline, claim linkage and chapter ordering fixtures.
* **Estimated Cost Drivers:** Script generation follows configured bounded reservation.
* **Unverified Assumptions (TBD):** Long-form editorial structure and duration target remain configurable.
* **Rollback & Recovery:** Keep versioned skill; pin each job to its script skill revision.

#### `TSK-P3-SEG-14`: Segmented Long-form Media & Fair Render Queue
* **Scope:** Synthesize and render Long-form by chapter/segment with input-hashed checkpoints; retry only a failed chapter/segment. Use fair priority scheduling so Long-form work cannot indefinitely block Shorts and Shorts cannot starve Long-form, while preserving the shared heavy-media limit. Enforce profile-based disk reservations and configurable bounded stage timeouts.
* **Dependencies:** `TSK-P3-LNG-13`, `TSK-P3-AUD-03`, `TSK-P3-CAP-07`, `TSK-P3-AST-09`, `TSK-P3-FMT-06`, `TSK-P3-VID-04`, `TSK-P1-CHK-07`, `TSK-P1-HOST-10`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Simulated chapter failure retries that chapter only; priority tests show bounded service for both formats; disk exhaustion and timeout fail safely without deleting valid checkpoints.
* **Testing Requirements:** Chapter retry/checkpoint reuse, priority fairness, disk exhaustion and measured timeout fixtures.
* **Estimated Cost Drivers:** Long-form cap and stage timeouts remain bounded but TBD until Windows benchmarks.
* **Unverified Assumptions (TBD):** Segment duration, disk ceiling, render timeout and fairness weights.
* **Rollback & Recovery:** Preserve validated chapters; rerun only changed or invalidated segments.

#### `TSK-P3-REV-12`: Targeted Revision and Artifact Invalidation
* **Scope:** Support revision types `metadata_only`, `thumbnail_only`, `rerender`, `chapter_specific`, `script_revision`. Recompute only affected downstream stages; preserve valid checkpoint/cache artifacts and never repeat research, TTS, STT or rendering unless the relevant input hash changed.
* **Dependencies:** `TSK-P1-CHK-07`, `TSK-P2-RPK-08`, `TSK-P3-CAP-07`, `TSK-P3-SEG-14`, `TSK-P3-META-15`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Revision matrix identifies invalidated stages by upstream hashes; unaffected artifacts remain reusable; every revision creates an auditable revision record.
* **Testing Requirements:** One fixture per revision type, cache hit/miss and no-duplicate-paid-call assertions.
* **Estimated Cost Drivers:** Only regenerated stages reserve costs.
* **Unverified Assumptions (TBD):** Reviewer revision categories and supported edit boundaries.
* **Rollback & Recovery:** Restore previous revision snapshot; never overwrite historical reviewed artifacts.

#### `TSK-P3-QC-11`: Format-aware Production Quality Gate
* **Scope:** Produce `qc_report.json` after render and before review. Check claim IDs/status, glossary terms, hook/title and sibling duplication, pronunciation flags, caption text/timing, clipping/silence, black/frozen frames, missing assets, timeline coverage, aspect ratio, codec and full media decode, rights eligibility, and profile-specific requirements. Automated checks do not guarantee factual accuracy.
* **Dependencies:** `TSK-P3-FMT-06`, `TSK-P3-SCR-02`, `TSK-P2-GLS-10`, `TSK-P3-CAP-07`, `TSK-P3-AST-09`, `TSK-P3-VID-04`, `TSK-P3-FF-05`, `TSK-P3-META-15`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Only QC-passing jobs with ready review materials transition to `PENDING_REVIEW`; any failed check carries machine-readable evidence and blocks that transition until corrected. Human editorial and rights decisions happen after the package is presented.
* **Testing Requirements:** One pass/fail fixture for each check and both formats; corruption and missing-artifact fixtures.
* **Estimated Cost Drivers:** Local CPU; bounded decode and analysis time.
* **Unverified Assumptions (TBD):** Detection tolerances for frozen frames, clipping and silence until measured.
* **Rollback & Recovery:** Re-run only failed QC checks after relevant upstream change; retain prior reports.

#### `TSK-P3-AUD-03`: Voiceover Synthesis & Whisper Word Alignment
* **Subtasks:**
  - `TSK-P3-AUD-03.1`: Select one TTS path after verifying current terms, availability, Windows behavior and price; no second engine or fallback is maintained.
  - `TSK-P3-AUD-03.2`: Implement audio cache keying on SHA-256 of voiceover text.
  - `TSK-P3-AUD-03.3`: Compare local faster-whisper with Groq-hosted Whisper on accuracy, word timestamps, speed, RAM/CPU/GPU, privacy, price and reliability. Select one; faster-whisper requires a local hardware benchmark.
  - `TSK-P3-AUD-03.4`: Output word timing and pronunciation verification records; do not author canonical caption text from STT.
* **Dependencies:** `TSK-P1-FS-03`, `TSK-P3-SCR-02`, `TSK-P3-LNG-13`, `TSK-P1-BUD-06`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** TTS voice passes a blind human rubric on at least three representative scripts, with intelligibility, pronunciation errors, pacing/artifacting and preference recorded; reviewers set pass threshold before scoring. STT timing/accuracy and resource use are benchmarked against labeled fixtures; no unmeasured tolerance is claimed.
* **Testing Requirements:** Audio alignment test comparing Whisper output against known ground-truth audio clips; mock test using valid uncompressed RIFF/WAV encoder (`wave` module) and valid MP3 test fixture.
* **Estimated Cost Drivers:** TTS path cost remains TBD until verified; local processing is measured as host resource use.
* **Unverified Assumptions (TBD):** Host machine CPU/GPU capability for local `faster-whisper` inference speed (TBD).
* **Rollback & Recovery:** Retry within configured bounds, then fail the stage and resume from last valid checkpoint; alternate TTS is deferred.

#### `TSK-P3-VID-04`: FFmpeg Template Rendering & Benchmark
* **Subtasks:**
  - `TSK-P3-VID-04.1`: Implement the MVP FFmpeg renderer interface and simple reusable profile-driven templates; FFmpeg is the sole MVP renderer.
  - `TSK-P3-VID-04.2`: Implement profile-driven vertical Short and horizontal Long-form templates with captions and rights-cleared timeline assets; optional motion effects are deferred.
  - `TSK-P3-VID-04.3`: Pass structured file manifests to FFmpeg using safe argument arrays and no shell; subtitle/overlay inputs remain staged files.
  - `TSK-P3-VID-04.4`: Serialize memory-intensive media work through the shared heavy-media slot.
  - `TSK-P3-VID-04.5`: Verify the chosen FFmpeg binary build, version, configuration flags and linked components; record provenance and licensing review.
* **Dependencies:** `TSK-P1-FS-03`, `TSK-P3-FMT-06`, `TSK-P3-CAP-07`, `TSK-P3-AST-09`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** On the named implementation host, a repeatable benchmark records configuration, render duration, output integrity and resource use. Performance threshold is set only after measurement; no unmeasured speed guarantee. Licensing eligibility is documented before production use.
* **Testing Requirements:** Windows host fixture verifies ASS subtitle filter, libass/font availability, output resolution, audio track and full decode for both profiles.
* **Estimated Cost Drivers:** Host compute and renderer license costs are TBD until measured/verified.
* **Unverified Assumptions (TBD):** Measured FFmpeg host resource use and exact binary build/license review (TBD).
* **Rollback & Recovery:** Re-run within bounded resource limits; FFmpeg remains the only MVP renderer. Any future renderer proposal requires a separate decision and evidence.

#### `TSK-P3-FF-05`: FFmpeg Post-Processing, Audio Mix & Final Mastering
* **Subtasks:**
  - `TSK-P3-FF-05.1`: Implement deterministic FFmpeg pipeline for background music ducking (sidechain compression against voiceover).
  - `TSK-P3-FF-05.2`: Add sound effects (whoosh, pop, hit) at timestamps defined by script cues.
  - `TSK-P3-FF-05.3`: Apply loudness normalization using a target validated for the selected YouTube format; document target and measure output.
  - `TSK-P3-FF-05.4`: Output final `master.mp4` and generate low-res 480p preview clip for Telegram approval.
* **Dependencies:** `TSK-P3-VID-04`, `TSK-P3-FMT-06`, `TSK-P1-BUD-06`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Outputs meet the selected profile's audio, codec, resolution and size requirements; measured values are in the manifest. Preview limits are configurable for the review channel and do not constrain final deliverables.
* **Testing Requirements:** Automated FFprobe test asserting resolution, audio channels, loudness, and container integrity.
* **Estimated Cost Drivers:** Local CPU only ($0.00).
* **Unverified Assumptions (TBD):** FFmpeg sidechain ducking filter complexity and execution time on Windows (TBD).
* **Rollback & Recovery:** Re-run master step without audio ducking filter if FFmpeg encounters filtergraph error.

#### `TSK-P3-META-15`: Review-Ready Metadata & Thumbnail Package
* **Scope:** Generate title/description, tags, category, format-specific metadata, Long-form chapter list, required disclosure fields and thumbnail assets using profile-specific Shorts and Long-form thumbnail requirements. Present artifacts to human reviewer; no publish until reviewed.
* **Dependencies:** `TSK-P3-SCR-02`, `TSK-P3-LNG-13`, `TSK-P3-FF-05`, `TSK-P3-FMT-06`, `TSK-P2-RPK-08`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** All required metadata fields validate for the selected format; chapter entries map to the final Long-form timeline; thumbnail candidate matches the profile and is present for human review; all materials are ready before `PENDING_REVIEW`.
* **Testing Requirements:** Shorts/Long-form metadata schemas, chapters, disclosure requirements, thumbnail dimensions/readability and missing-material rejection fixtures.
* **Estimated Cost Drivers:** Local generation; any paid model request is budgeted at the producing stage.
* **Unverified Assumptions (TBD):** Exact disclosure fields required by current content/account circumstances; thumbnail design rubric.
* **Rollback & Recovery:** Metadata-only or thumbnail-only revisions regenerate only affected artifacts.

#### `TSK-P3-GATE-08`: Phase 3 Production Gate
* **Dependencies:** `TSK-P3-RTR-01`, `TSK-P3-SCR-02`, `TSK-P3-LNG-13`, `TSK-P3-FMT-06`, `TSK-P3-AUD-03`, `TSK-P3-CAP-07`, `TSK-P3-AST-09`, `TSK-P3-VID-04`, `TSK-P3-FF-05`, `TSK-P3-META-15`, `TSK-P3-QC-11`, `TSK-P3-SEG-14`, `TSK-P3-REV-12`, `TSK-P1-CHK-07`, `TSK-P1-HOST-10`.
* **Acceptance Criteria:** Produce one QC-passing Short AND one QC-passing Long-form fixture artifact using mock inputs first, including captions, rights-eligible assets/fallback, thumbnail and metadata. Record measured duration, resolution, audio/container/decode checks, host hardware/OS, disk/RAM use, timeouts and cost estimates. Long-form segment retry and fair queue evidence pass. Targeted revision evidence passes for every revision type (`metadata_only`, `thumbnail_only`, `rerender`, `chapter_specific`, `script_revision`) on the fixtures: hash-based invalidation re-runs only affected stages, unaffected artifacts and paid results are reused, and each revision returns through QC to `PENDING_REVIEW` (TESTING §6.20).
* **Dependencies for next phase:** Phase 4 publishing work starts only after this gate passes.

---

### 6. Phase 4: Distribution, Analytics & MVP Operational Rhythm

#### `TSK-P4-PUB-01`: YouTube-First Publishing Module
* **Subtasks:**
  - `TSK-P4-PUB-01.1`: Implement YouTube upload client with OAuth2; verify current API quota, project status, and upload restrictions from official documentation before enabling uploads. Record verified limits/date; do not preserve the obsolete private-only restriction for unverified projects. Keep safe test uploads explicitly `unlisted` and require explicit privacy plus human approval for publication.
  - `TSK-P4-PUB-01.2`: Configure default upload privacy as `unlisted` for test uploads; enforce human Telegram approval with explicit target privacy choice (`unlisted`, `public`, `private`) before publishing.
  - `TSK-P4-PUB-01.3`: Validate and upload the approved metadata package, chapters and thumbnail; after video processing succeeds, call the supported thumbnail upload method and read back the applied thumbnail/status before marking publishing complete. Pinning comments and other platform operations are deferred.
  - `TSK-P4-PUB-01.4`: Persist upload request key/session state before transmission; reconcile timeout/unknown results before retry; prevent blind duplicate upload. TikTok and other platforms are deferred.
  - `TSK-P4-PUB-01.5`: Before any upload bytes, in the same transaction as the `APPROVED → PUBLISHING` claim, re-run the plan/package eligibility guard and re-validate every asset used by the deliverable's current revision: still valid and verified, not expired, not revoked, not `RIGHTS_REVIEW_REQUIRED`, and cleared for YouTube and the intended (including commercial) use (ARCHITECTURE §2.2.2 step 0). Any failure moves the job to `HOLD_ELIGIBILITY_REVIEW` for human review; no upload, marker or automatic retry.
* **Dependencies:** `TSK-P1-TG-04`, `TSK-P2-MED-04`, `TSK-P3-GATE-08`, `TSK-P3-META-15`, `TSK-P3-QC-11`, `TSK-P1-BUD-06`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Upload requires explicit approval and privacy choice, QC-passing review materials, a passing pre-upload plan/package eligibility and asset rights/expiry re-check, a documented rights basis for any GTA VI material, verified current platform constraints, and persisted request/session state before transmission; a failed re-check stops publishing in `HOLD_ELIGIBILITY_REVIEW` with no upload attempt; uncertain results are reconciled before retry. Thumbnail upload waits for successful processing and is read back; `PUBLISHED` requires verified video URL/status and thumbnail result. Record current quota facts at implementation; no obsolete quota or private-only claim.
* **Testing Requirements:** Mock upload tests for duplicate request, timeout-after-remote-success, failed upload, readback reconciliation, and each pre-upload rights/expiry failure (TESTING §6.22); live sandbox only after platform prerequisites are verified.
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
  - `TSK-P4-OPS-03.2`: Monitor stability, reservations, settlements, actual usage, render measurements, and all cost categories; disclose shared ResearchPackage allocation and developer subscriptions separately.
  - `TSK-P4-OPS-03.3`: Enforce format-aware rules from `COST_CONTROL.md`: Shorts target $0.50 empirical and proposed per-job cap $0.75; Long-form has a bounded cap marked TBD pending benchmark; all jobs share $1.50 rolling-24-hour and $50 calendar-month caps. Include rejected, failed and abandoned jobs in actual production cost reporting.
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
* **Dependencies:** `TSK-P4-PUB-01`, `TSK-P4-OPS-03`, `TSK-P1-BUD-06`, `TSK-P3-GATE-08`.
* **Acceptance Criteria:** Seven-day production/cost report includes format/stage/package/deliverable ledger reconciliation, failed/rejected/abandoned outcomes, budget reservations/settlements, publishing and thumbnail verification, approval/rights records, recovery outcomes, and actual throughput. Analytics data is not required; report separately. Live publishing remains disabled until OAuth, quota, rights and explicit privacy behavior are verified.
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
| 0 | Merged blueprint baseline exists. | Nine documents consistent; task IDs unique, dependencies resolve and graph acyclic; unresolved external facts explicitly marked; no critical blocker hidden or treated as resolved (the commercial rights blocker stays OPEN and is enforced at rendering of Rockstar/uncleared assets and at Phase 4 live publishing). |
| 1 | Phase 0 gate passes; Windows host and `DATA_ROOT` selected. | `TSK-P1-GATE-08`: durable queue, dispatcher/dependencies/capacity, single claims, isolated worker lifecycle, exception/timeout/shutdown behavior, reservations/settlements, verified off-device backup and bounded startup/in-run recovery all pass host evidence; mock review ends in `APPROVED`, never `PUBLISHING`. |
| 2 | Phase 1 exit gate passes. | `TSK-P2-GATE-07`: compliant connector/manual intake, ten fixture-backed valid pitches, versioned evidence-backed ResearchPackages, rights checks, valid human-approved ContentPlans and claims traceability pass. |
| 3 | Phase 2 exit gate passes; provider/TTS/STT/FFmpeg facts and bounded costs verified. | `TSK-P3-GATE-08`: one QC-passing Short AND one QC-passing Long-form fixture, format tests, media rights and checkpoints pass; Windows host, disk/time/memory, audio quality, STT accuracy/timing, segmented retries and queue fairness have evidence. |
| 4 | Phase 3 exit gate passes; OAuth/current YouTube constraints and rights basis verified before live publishing. | `TSK-P4-GATE-06`: human approval + explicit privacy + idempotent video/thumbnail verification; seven-day ledger/stability report fits finite format caps and shared $1.50 rolling-day/$50 monthly caps. Analytics is not required. |
| 5 | Phase 4 gate passes and production pipeline is functional. | `TSK-P5-GATE-04`: backend events map to correct city states, idle means no activity, stale/reconnect behavior validated; no fabricated animation. |
