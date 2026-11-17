# System Architecture & Technical Specifications
## GTA VI Content Factory & AI Agent City

---

### 1. High-Level System Architecture

The GTA VI Content Factory is designed as a modular, monolithic asynchronous backend driving an isolated media processing pipeline, exposed to human operators via a Telegram Bot gateway and visualized via an optional, decoupled Babylon.js 3D web client.

```mermaid
graph TB
    subgraph External Clients & Controllers
        TG[Telegram Bot Client / Admin User]
        WEB3D[Babylon.js 3D Agent City - Phase 5 SSE Client]
        CRON[System Scheduler / Asyncio Clock]
    end

    subgraph Central Backend Core - Python 3.11+ / FastAPI
        API[FastAPI Gateway & REST Endpoints]
        OUTBOX[(Event Outbox Table - Phase 1+)]
        SCHED[Job Scheduler & Queue Manager]
        STATE[Job State Machine Engine]
        AUTH[Security & Token Auth]
        SSE[Phase 5: SSE Stream /api/v1/events/stream]
    end

    subgraph Data & Storage Layer
        DB[(SQLite 3 Database - WAL Mode)]
        KBASE[(GTA VI Knowledge Base - FTS5 Full-Text)]
        MRR[(Reusable media_assets + asset_usage)]
        FS[Filesystem Asset Depot / Shared Storage]
    end

    subgraph Execution & Worker Sandbox Pool
        W1[Shared Worker Pool: source intake / evidence / ContentPlan]
        W2[Shared Worker Pool: format script / TTS / captions]
        W3[Shared Worker Pool: assets / FFmpeg / QC]
        W4[Shared Worker Pool: review / publishing]
    end

    subgraph External Service Gateways
        ROUTER[Configurable AI Model Router]
        TTS[One verified TTS path (selection gated)]
        FFMPEG[FFmpeg / ffprobe and selected STT subsystem]
        SOCIAL[YouTube Data API v3 (gated)]
    end

    TG <-->|Commands & Approval Callbacks| API
    WEB3D <--|Phase 5 Real-Time SSE Stream| SSE
    CRON -->|Tick Triggers| SCHED

    API --> STATE
    SCHED --> STATE
    STATE <--> DB
    STATE --> OUTBOX
    OUTBOX -.->|Phase 5 Dispatch| SSE
    STATE --> W1 & W2 & W3 & W4

    W1 <--> KBASE
    W1 <--> MRR
    W1 <--> ROUTER
    W2 <--> ROUTER
    W2 <--> TTS
    W2 <--> FFMPEG
    W3 <--> FFMPEG
    W4 <--> SOCIAL

    W1 & W2 & W3 & W4 <-->|App-Level Scoped Workspaces| FS
```

---

### 2. Core Subsystems

#### 2.1. Central Backend (FastAPI + Asyncio)
* **Framework:** FastAPI running on Uvicorn (single-process in MVP to simplify SQLite thread safety; multi-worker with PostgreSQL if upgraded).
* **Role:** Serves REST administrative endpoints, hosts SSE event stream (Phase 5 only), and coordinates asynchronous worker coroutines.
* **Separation of Concerns:** Zero direct AI prompt generation inside API routes. Endpoints simply mutate job state or trigger background task handles.
* **Worker Lifecycle vs. Durable Persistence:** `asyncio.TaskGroup` manages the runtime concurrency, error propagation, and cancellation of in-flight worker coroutines during an active process session. It does **not** provide durable job persistence. Durable state is exclusively committed to the SQLite database.
* **Worker Exception Isolation:** `asyncio.TaskGroup` cancels **every** sibling task when one child raises. The TaskGroup therefore only hosts long-lived *supervisor* coroutines (one per department plus the Telegram poller). Each job execution runs inside a supervisor-owned `try/except Exception` boundary that records the error, marks the task `FAILED`, and returns. Only `asyncio.CancelledError` (shutdown) and `KeyboardInterrupt` propagate. A supervisor that crashes is restarted with exponential backoff (1s → 60s cap) and an `event_outbox` alert; one bad job can never cancel other jobs or the review gateway.
* **Supported Launch Configuration (Windows 11):** Production runs exactly **one** Uvicorn process: `python -X utf8 -m uvicorn src.main:app --host 127.0.0.1 --port 8000 --workers 1` with **no `--reload`**. Rationale: multiple workers would run duplicate recovery sweeps and duplicate Telegram pollers (Telegram returns HTTP 409), and on Windows several Uvicorn versions install `WindowsSelectorEventLoopPolicy` when `--reload`/`--workers` is used, under which `asyncio.create_subprocess_exec` raises `NotImplementedError`. `--reload` is permitted for API-only development with workers disabled (`WORKERS_ENABLED=false`).
* **Event-Loop-Independent Subprocesses:** All child processes use the shared helper (§3.3). On Windows it creates the child suspended with documented `PROC_THREAD_ATTRIBUTE_JOB_LIST` membership in a private per-task Job Object, then resumes the primary thread. This establishes containment atomically at process creation, including if the backend exits during launch. The Proactor/Selector loop never owns a child process handle; waits and blocking termination run through `asyncio.to_thread`. POSIX uses `Popen` in a new session. Startup logs the active loop class for diagnostics.
* **Single-Instance Lock:** On startup the backend acquires an exclusive lock at `%DATA_ROOT%\run\backend.lock` with zero wait. Windows uses a stable, non-truncating lock file and `msvcrt.locking`; it never opens an existing lock with truncation or unlinks it on release. POSIX uses `filelock.FileLock`. The OS releases either lock when its process dies. The backend PID is written to `%DATA_ROOT%\run\backend.pid` so operators can stop exactly this process (`taskkill /PID <pid>`, without `/T`; the per-child Job Objects remove its descendants), never by image name or process tree.
* **Graceful Shutdown:** `loop.add_signal_handler` is not implemented on Windows; shutdown relies on Uvicorn's own `signal.signal(SIGINT/SIGBREAK)` handling and the FastAPI `lifespan` exit. On lifespan exit: stop dispatching, cancel supervisors, terminate child process trees (§3.3), wait ≤10s, then close database connections. Abrupt exits (console close, power loss, `TerminateProcess`) are covered by the Job Object kill-on-close guarantee and the startup recovery sweep.
* **Host Power Management:** While any job is in an active production state, the backend calls `SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)` via stdlib `ctypes` to prevent Windows sleep mid-render, and clears it when idle.

#### 2.2. Database & Persistence Layer (SQLite WAL)
To avoid the operational cost and memory footprint of running PostgreSQL and Redis servers during Phase 0–4, the architecture adopts **SQLite 3 in Write-Ahead Logging (WAL) mode**.

* **Pragmas Configured on Connection:**
  ```sql
  PRAGMA journal_mode = WAL;
  PRAGMA synchronous = FULL;        -- see durability trade-off below
  PRAGMA foreign_keys = ON;
  PRAGMA busy_timeout = 10000;
  PRAGMA cache_size = -64000;       -- 64MB memory cache
  PRAGMA journal_size_limit = 67108864; -- truncate WAL to 64MB after checkpoints
  ```
* **Database Location:** The database lives at `%DATA_ROOT%\db\factory.db` (see §3.1), never inside an OneDrive-synchronized folder, a network share, or the Git repository. `factory.db`, `factory.db-wal`, and `factory.db-shm` form **one unit**: they are never copied, moved, or deleted individually while any connection is open.
* **Durability Trade-off (`synchronous = FULL`):** In WAL mode, `NORMAL` never corrupts the database but may roll back the most recent commits after a power loss or OS crash. For this system that is not harmless: a `PUBLISHED` job could revert to `PUBLISHING` and trigger a reconciliation (§2.2.2). Write volume is tiny (tens of transactions per job), so the extra fsync per commit is negligible. `FULL` is therefore the default. If a Phase 1 benchmark shows a measurable bottleneck, high-volume, low-value writes (e.g. progress events) may move to a separate `NORMAL` connection; FSM transitions and the cost ledger stay on `FULL`.
* **Concurrency Model & Writer Constraints:** SQLite WAL mode permits **unlimited concurrent readers, but strictly only one writer at a time**.
  - **`BEGIN IMMEDIATE` for every write transaction.** Python's `sqlite3`/`aiosqlite` default (deferred `BEGIN`) starts a read transaction that later upgrades to a write; if another writer committed meanwhile, SQLite returns `SQLITE_BUSY` **immediately, without honoring `busy_timeout`**. All write transactions must take the write lock up front with `BEGIN IMMEDIATE` (SQLAlchemy: driver-level `isolation_level=None` plus a `begin` event listener that emits `BEGIN IMMEDIATE`; read-only sessions emit plain `BEGIN`).
  - **Serialized writer strategy.** All writes go through a single `DatabaseWriter` that holds one dedicated write connection guarded by an `asyncio.Lock`. Readers use a separate small pool. This makes single-writer behavior explicit instead of relying on lock contention, and `busy_timeout = 10000` remains as a safety net for the backup job and external tools.
  - **Short transactions.** A write transaction must never span a network call, an LLM call, a subprocess, or file I/O. Pattern: read inputs → release → do work → open `BEGIN IMMEDIATE` → conditional update → commit. Target <5ms.
  - **Conditional (compare-and-set) transitions.** Every FSM transition is `UPDATE jobs SET current_state = :to, state_version = state_version + 1, updated_at = :now WHERE job_id = :id AND current_state = :from AND state_version = :expected_version`, and the caller proceeds only if `rowcount == 1`. A zero row count means another actor (a duplicate Telegram callback, the recovery sweep, the watchdog) already moved the job; the caller logs and stops. The matching `event_outbox` insert happens in the same transaction.
  - **WAL size control.** Long-lived read transactions block checkpointing. Readers must not hold transactions open across `await` points (relevant to Phase 5 SSE). When the pipeline is idle, a maintenance task runs `PRAGMA wal_checkpoint(TRUNCATE)`.
* **Same-Host Requirement:** SQLite WAL relies on shared memory (`.shm`) and OS-level file locks. Therefore, **all accessing processes must reside on the same physical host**. SQLite WAL cannot be safely mounted or accessed across network filesystems (e.g., NFS, SMB, or distributed object mounts). Cloud-sync clients (OneDrive, Dropbox, Google Drive) are treated as network filesystems for this rule.
* **Migration Safeguard:** All schema definitions utilize SQLAlchemy 2.0 / Alembic models (SQLite migrations use `render_as_batch=True`). **Migration policy:** startup never upgrades the schema; it refuses to start unless the database is at the Alembic head revision. The initial migration (`0001`) runs only against a new, empty database and needs no backup. Every later migration is an explicit operator command that first requires a verified backup (§2.2.4, `TSK-P1-BCK-09`). If write throughput or multi-host distribution requires it in Phase 5+, the data layer switches to PostgreSQL by updating the connection string without rewriting business logic.

##### 2.2.1. Durable Job Recovery After Restarts
Job persistence is decoupled from in-memory task runners. With `synchronous = FULL`, SQLite requests its strongest WAL durability behavior for committed transitions; actual power-loss guarantees still depend on the Windows host and storage device. However, **work in progress at crash time is uncertain**, so recovery must be conservative. On startup, after acquiring the single-instance lock and before any supervisor starts, the backend runs a recovery reconciliation sweep:
1. **Orphaned processes (verification only):** Every child ran in a private kill-on-close Job Object (§3.3), so backend death already terminated its descendants. Recovery reads `tasks.child_pid` / `tasks.child_started_at` for tasks in `RUNNING` and only *verifies* absence: if a live process with that PID *and* matching creation time still exists, it records an alert and blocks workspace cleanup for that job. It never kills by PID tree or image name. PID matching alone is insufficient because Windows reuses PIDs.
2. **Orphaned temp files:** Deletes only staged files matching the §3.2 naming pattern that the checkpoint manifest (`TSK-P1-CHK-07`) does not record as verified-staged outputs. A verified staged output preserved after a locked-target failure (§3.2 rule 4) is never deleted by recovery; the normal retry policy promotes or supersedes it.
3. **Interrupted tasks:** Marks `RUNNING` tasks `FAILED` with `error_message = 'interrupted_by_restart'`.
4. **Job classification by state:**

   | State at crash | Recovery action |
   |---|---|
   | `DRAFT_QUEUED`, `HOLD_BUDGET_EXCEEDED`, `HOLD_ELIGIBILITY_REVIEW`, `PENDING_REVIEW`, `PUBLISH_VERIFICATION_REQUIRED` | Left in place; `DRAFT_QUEUED` re-runs the eligibility guard when next claimed. `PENDING_REVIEW` re-sends the review card only if `review_message_id` is NULL. `PUBLISH_VERIFICATION_REQUIRED` re-sends its alert. |
   | `RESEARCHING`, `SCRIPTING`, `VOICING`, `CAPTIONING`, `ASSET_SELECTION`, `RENDERING`, `METADATA`, `QC`, `RECOVERING` | Counts as a bounded recovery attempt, then resumes from the last **valid** checkpoint (§2.2.3). |
   | `APPROVED` | No upload has started. Safe to remain eligible for Publisher claim; only Publisher transitions it to `PUBLISHING`. |
   | `PUBLISHING` | **Never** retried automatically. Compare-and-set to `PUBLISH_VERIFICATION_REQUIRED`, then reconcile (§2.2.2). |
   | Terminal (`PUBLISHED`, `REJECTED`, `FAILED`, `CANCELLED`) | No action. |
5. **Bounded recovery attempts (poison-job protection):** Startup and in-run recovery after a worker/process loss use the same serialized reconciliation path. In the same `BEGIN IMMEDIATE` transaction that moves a job to `RECOVERING`, the governor increments `jobs.recovery_attempts` before resuming work. If `recovery_attempts` exceeds the explicitly configured, mandatory `MAX_RECOVERY_ATTEMPTS`, the job goes to `FAILED` with reason `recovery_limit_exceeded` and a Telegram alert; it is never requeued automatically. No default is defined. Watchdog retries and restart recoveries share the ceiling. `PUBLISHING` is never automatically retried.
6. **Checkpoint preservation:** Recovery never deletes valid checkpoints. Only artifacts that fail validation (§2.2.3) are moved to `superseded/` (not deleted) before resuming.

**In-run recovery state:** When a worker exits unexpectedly or its watchdog confirms process loss, the dispatcher records the task failure and, if retry/recovery budget remains, commits the active job's transition to `RECOVERING` with an incremented attempt and outbox event before rescheduling from the last valid checkpoint. Normal task exceptions remain isolated to that task; `PUBLISHING` goes to reconciliation and is never auto-retried. Exhausted limits transition to `FAILED` and alert the operator.

##### 2.2.2. Publishing Idempotency & Upload Reconciliation
`videos.insert` is **not idempotent**: repeating it creates a second YouTube video and consumes another call from the separate current upload-call bucket; verify its live limit before operation. The publishing protocol is therefore:
0. **Final eligibility and rights check before any bytes.** In the same `BEGIN IMMEDIATE` transaction as the `APPROVED → PUBLISHING` claim, the Publisher re-runs the eligibility guard (§2.4) and checks every `asset_usage` row of the deliverable's current revision against its `media_assets` record: `review_status` is active and verified (not revoked and not `RIGHTS_REVIEW_REQUIRED`), `expires_at` is NULL or later than now, `allowed_platforms` includes YouTube, and `commercial_use_status` covers the approved use. Rights references in the pinned ResearchPackage are re-checked the same way. Any failure commits `APPROVED → HOLD_ELIGIBILITY_REVIEW` instead, records the failing asset IDs and reason, and sends a Telegram alert; no marker is created, no upload session is opened and nothing is retried automatically. After human resolution the job returns to `PENDING_REVIEW` for fresh approval (or to the earliest affected stage if an asset is replaced).
1. **Marker before bytes.** The Publisher claim transition `APPROVED → PUBLISHING` generates `publish_marker = "cf:{job_id}:{uuid4}"` and stores it in `jobs` in the same transaction. The marker is embedded in the video description (final line) and as a private tag, so the upload can be found later.
2. **Resumable upload only.** Uploads use the YouTube resumable upload protocol. The session URI is persisted to `jobs.upload_session_uri` (treated as a secret; never logged) **before** the first byte is sent, and `upload_bytes_confirmed` is updated as chunks are acknowledged.
3. **On upload success,** record the response `video_id` and verify remote status/URL. Wait until processing succeeds, then call `thumbnails.set` for the approved thumbnail and verify the applied result. Commit `PUBLISHING → PUBLISHED` only after both video and thumbnail outcomes are verified. If thumbnail application is temporarily unavailable, retain the video ID and resume only thumbnail verification; never issue another video insert.
4. **On crash or ambiguous failure** (timeout, connection reset, 5xx after the final chunk), the job is **not** re-uploaded. Reconciliation runs:
   - a. If `upload_session_uri` exists, query its status (`PUT` with `Content-Range: bytes */{size}`). `200/201` → upload completed: record `video_id`, verify status/URL, then continue through thumbnail processing/application/readback in step 3 before committing `PUBLISHED`. `308` → resume from the confirmed byte offset with the same session. `404/410` → session expired or unknown: continue to (b).
   - b. Search the channel's uploads playlist (`playlistItems.list`, 1 unit from the default pool, not the `search.list` bucket) for the `publish_marker` in recent items.
   - c. Exactly one match → verify remote status/URL, record its `video_id`, then continue through thumbnail processing/application/readback in step 3 before committing `PUBLISHED`. Multiple matches → go to `PUBLISH_VERIFICATION_REQUIRED` (a duplicate exists; the human deletes the extra one).
   - d. No match → **still uncertain**, because newly uploaded videos can take minutes to show up in listings. Go to `PUBLISH_VERIFICATION_REQUIRED` and send a Telegram card with buttons `[ Video is live: enter URL ]`, `[ Not uploaded: retry upload ]`, `[ Abandon ]`.
5. **A new `videos.insert` is only issued after an explicit human click** confirming no upload exists, and it always uses a new `publish_marker`. Automatic retries are limited to resuming an existing session.

##### 2.2.3. Checkpoint Integrity & Revision Invalidation
A checkpoint manifest records input hash, output checksum, revision, artifact location, completion state and UTC creation timestamp. A checkpoint is valid only if **all** of the following hold. "The file exists" is never sufficient.
1. An `assets` row exists with `is_valid = 1` for `(job_id, asset_type, revision)`.
2. The file's SHA-256 matches `assets.checksum_sha256` and its size matches `file_size_bytes`.
3. `assets.input_sha256` equals the hash of the upstream inputs that produced it, recomputed now. Voice segments store the hash of script text plus TTS provider/voice ID; timing records store the voice checksum; canonical ASS captions store hashes of script text, alignment, profile/style and safe-zone configuration; render segments store hashes of script, ASS, timeline, asset checksums and profile/template version.
4. Media artifacts additionally pass an `ffprobe` sanity check (container opens; duration within ±0.5s of the expected value).

Dependency chain: approved `ResearchPackage` + `ContentPlan` → format-specific script/outline → voice segments → canonical captions (ASS) + asset timeline → render segments/final video → metadata/thumbnail package → QC report → review preview. Every artifact stores hashes of actual upstream inputs; targeted revisions invalidate only descendants of changed inputs.

**Reusable research:** `ResearchPackage` versions connect many-to-many to source snapshots, atomic claims, and claim-evidence records. They store source URL, retrieval time, normalized content hash, permitted snapshot location, source locator/timestamp, verification status, rights references, freshness TTL, and provenance. Snapshot retention follows source terms. A human-approved `ContentPlan` references one package version and describes multiple independent deliverables (format, angle, claims, hook and intended viewer value). Shared research cost is charged once to the package, with transparent non-additive allocation to outputs. Package and plan lifecycle statuses and the production admission guard are defined in §2.4 ("ResearchPackage & ContentPlan Status Register" and "Production Admission & Eligibility Guard").

**Format profiles:** Versioned `shorts_v1` (9:16) and `longform_v1` (16:9) profiles define resolution, configurable editorial duration target, script structure and pacing, subtitle layout/safe zones, audio settings, FPS/encoding, thumbnail/metadata requirements, QC thresholds, finite cost ceiling and stage timeouts. Technical Shorts eligibility is separate from editorial target; 58 seconds is not a platform ceiling. Long-form targets remain configurable/TBD. Paid Long-form work is blocked until a finite per-job cap is configured.

**Long-form:** The dedicated skill produces outline, cold open, chapters/segments, narrative development, recap/conclusion, factual claim IDs and chapter timestamps. TTS/render checkpoints are per chapter/segment; a failed segment can be retried without rerunning valid chapters. Fair priority scheduling shares the heavy-media slot so neither format starves. Long renders use bounded disk reservations and measured, configurable timeouts.

**Captions and assets:** Script text is canonical. STT supplies timing and pronunciation verification, never replacement wording. Caption Builder applies profile-specific line breaks, safe zones and styles, emits ASS and validates timing. Reusable `media_assets` hold asset-level rights evidence; `asset_usage` records deliverable/timeline use. Every timeline interval has eligible visual coverage or an explicitly approved no-media fallback. Original graphics use deterministic Pillow where practical. Recording gameplay does not by itself establish commercial rights in underlying game IP.

**QC and review:** A dedicated stage writes `qc_report.json` before `PENDING_REVIEW`, checking claim IDs/status, glossary, sibling hook/title duplication, pronunciation, subtitle text/timing, clipping/silence, black/frozen frames, missing assets, timeline coverage, aspect ratio, codec/full decode, rights and profile criteria. Automated QC does not guarantee factual accuracy; human editorial and rights review remain required. Metadata and thumbnail assets must be ready before the review card.

**Targeted revisions:** `metadata_only`, `thumbnail_only`, `rerender`, `chapter_specific`, and `script_revision` preserve valid checkpoints and caches. Research, TTS, STT or rendering repeats only when an upstream input hash changes.

**Revision invalidation:** A revision stores its type and target input hash. In the same transaction, the job revision increments and only artifacts downstream of the changed input are invalidated; superseded files move to `workspaces/{job_id}/superseded/r{old_revision}/`. `metadata_only` and `thumbnail_only` begin at `METADATA`; `rerender` begins at `RENDERING`; `chapter_specific` begins at the earliest affected segment-level stage of the changed chapter or segment: `VOICING` when its narration changes, `CAPTIONING` when only its caption text, timing or style changes, `ASSET_SELECTION` when only its visual assets or timeline change, or `RENDERING` when only its render changes; `script_revision` begins at `SCRIPTING`. Valid research, voice, timing and render checkpoints are retained whenever their inputs remain unchanged.

##### 2.2.4. Backup, Verification & Retention
Copying `factory.db` with the file system is **not** a valid backup under WAL: committed data may still be in `-wal`, and copying a live file produces torn pages.
* **Method:** The backend's own maintenance task uses the stdlib online backup API, `sqlite3.connect(src).backup(dst_conn, pages=1024, sleep=0.05)`, which produces a consistent snapshot while writers continue. `VACUUM INTO` is an acceptable alternative for manual use.
* **Procedure:**
  1. Back up to `%DATA_ROOT%\backups\daily\factory_YYYYMMDD_HHMM.tmp-<token>.db`.
  2. On the copy, run `PRAGMA integrity_check` (must return exactly `ok`), then `PRAGMA foreign_key_check` (must return no rows), and compare row counts of `jobs` and `cost_ledger` against the source.
  3. Close the copy, `fsync` it, and `os.replace` it to its final name. A backup that fails verification is deleted and raises a Telegram alert. The last good backup is never overwritten.
* **Schedule:** Daily at a quiet hour; immediately before every Alembic migration except the initial `0001` migration on a new, empty database; and on demand via `/backup` (Telegram).
* **Rotation:** Keep 7 daily, 4 weekly (Sunday's daily is promoted), and 6 monthly backups. Rotation deletes only files matching the exact backup naming pattern inside `%DATA_ROOT%\backups\`.
* **Off-device retention:** After verification, backups are encrypted and copied to the approved protected off-device destination; verify the copy checksum and retain encryption-key custody separately. A cloud-synced destination may receive closed verified backups only, never the live database. Retain 7 daily and 6 monthly off-device copies. Backups contain job metadata and upload session URIs but no API keys (§3.4).
* **Scope:** The database is the critical asset. Published masters in `%DATA_ROOT%\storage\published\` are checksummed in `assets` and copied off-device after publish. Active workspaces are reproducible and are not backed up.
* **Restore drill:** Monthly, restore the newest backup to a scratch path, run `integrity_check`, and start the backend against it in dry-run mode (`WORKERS_ENABLED=false`).

#### 2.3. Search Mechanism: FTS5 Full-Text vs. Semantic Search
* **FTS5 Full-Text Search (MVP):** SQLite FTS5 implements BM25 keyword search over tokenized text columns (lore snippets, verified facts, topic summaries). It provides sub-millisecond keyword lookup with zero external API dependencies and zero memory overhead.
* **Separation of Vector Search & Embeddings:** Cosine similarity requires dense numerical vector embeddings (e.g. from an embedding model) and a dedicated vector calculation mechanism (such as the `sqlite-vec` extension or in-memory array operations). 
* **Deferred Semantic Search:** In accordance with our core principle of avoiding premature complexity, semantic vector search is **explicitly deferred** for the MVP. Deduplication and claim cross-referencing will rely on deterministic SHA-256 hashes, normalized keyword sets, and FTS5 ranking until production topic volume empirically justifies adding dense vector embeddings.

#### 2.4. Core Database Schema & Canonical State Definitions

```mermaid
erDiagram
    TOPICS ||--o{ JOBS : generates
    TOPICS ||--o{ RESEARCH_PACKAGES : investigated_by
    JOBS ||--|{ TASKS : contains
    JOBS ||--o{ ASSETS : produces
    JOBS ||--o{ COST_LEDGER : incurs
    JOBS ||--o{ EVENT_OUTBOX : dispatches
    EVENT_OUTBOX ||--o{ OUTBOX_DELIVERY : delivered_via
    CLAIMS ||--o{ TOPICS : references
    RESEARCH_PACKAGES ||--o{ RESEARCH_PACKAGE_SOURCES : links
    SOURCES ||--o{ RESEARCH_PACKAGE_SOURCES : included_in
    RESEARCH_PACKAGES ||--o{ RESEARCH_PACKAGE_CLAIMS : links
    CLAIMS ||--o{ RESEARCH_PACKAGE_CLAIMS : included_in
    CLAIMS ||--o{ CLAIM_EVIDENCE : supported_by
    SOURCES ||--o{ CLAIM_EVIDENCE : supports
    RESEARCH_PACKAGES ||--o{ CONTENT_PLANS : informs
    CONTENT_PLANS ||--|{ DELIVERABLES : defines
    DELIVERABLES ||--o{ JOBS : produces
    MEDIA_ASSETS ||--o{ ASSET_USAGE : referenced_by
    DELIVERABLES ||--o{ ASSET_USAGE : uses
    RESEARCH_PACKAGES ||--o{ COST_LEDGER : incurs_shared

    TOPICS {
        string topic_id PK
        string title
        string raw_source_url
        float viral_score
        string status
        datetime created_at
    }

    JOBS {
        string job_id PK
        string topic_id FK
        string job_type
        string content_format
        string profile_version
        string research_package_id FK
        int package_version FK
        string content_plan_id FK
        int plan_version FK
        string deliverable_id FK
        string current_state
        int state_version
        int revision
        int recovery_attempts
        string held_from_state
        string hold_reason
        string recovering_from_state
        datetime workspace_cleaned_at
        datetime workspace_archived_at
        string approved_by
        string privacy_status
        string review_message_id
        string publish_marker
        string upload_session_uri
        int upload_bytes_confirmed
        string youtube_video_id
        datetime created_at
        datetime updated_at
    }

    TASKS {
        string task_id PK
        string job_id FK
        string department
        string agent_id
        string status
        int retry_count
        int child_pid
        datetime child_started_at
        string error_message
        datetime started_at
        datetime finished_at
    }

    COST_LEDGER {
        string ledger_id PK
        string job_id FK
        string task_id FK
        string cost_category
        string content_format
        string production_stage
        string research_package_id FK
        string deliverable_id FK
        string provider
        string model
        int tokens_input
        int tokens_output
        int estimated_microusd
        int settled_microusd
        int outstanding_microusd
        datetime logged_at
    }

    MEDIA_ASSETS {
        string media_id PK
        string asset_path
        string checksum_sha256
        string source_url
        string creator_or_rights_holder
        string source_timestamps
        string asset_owner
        string rights_basis
        string permission_evidence
        string allowed_platforms
        string commercial_use_status
        datetime expires_at
        string restrictions
        string review_status
        string reviewer_id
        datetime reviewed_at
        datetime created_at
    }

    ASSET_USAGE {
        string usage_id PK
        string media_id FK
        string deliverable_id FK
        string source_locator
        string timeline_interval
        string usage_status
    }

    RESEARCH_PACKAGES {
        string research_package_id PK
        int version PK
        string topic_id FK
        string status
        string status_reason
        int status_version
        string approved_by
        datetime approved_at
        datetime retrieved_at
        int freshness_ttl_seconds
        datetime freshness_expires_at
        string rights_references_json
        string provenance_hash
    }

    SOURCES {
        string source_id PK
        string source_url
        datetime retrieved_at
        string content_hash
        string snapshot_path
    }

    RESEARCH_PACKAGE_SOURCES {
        string research_package_id FK
        string source_id FK
        string source_locator
    }

    RESEARCH_PACKAGE_CLAIMS {
        string research_package_id FK
        string claim_id FK
    }

    CLAIM_EVIDENCE {
        string claim_id FK
        string source_id FK
        string locator
        string excerpt_hash
    }

    CONTENT_PLANS {
        string content_plan_id PK
        int version PK
        string research_package_id FK
        int package_version FK
        string status
        string status_reason
        int status_version
        string approved_by
        datetime approved_at
    }

    DELIVERABLES {
        string deliverable_id PK
        string content_plan_id FK
        int plan_version FK
        string content_format
        string angle
        string intended_value
    }

    EVENT_OUTBOX {
        int sequence PK
        string event_id UK
        string job_id FK
        string entity_type
        string entity_id
        string department_id
        string agent_id
        string event_type
        string from_state
        string to_state
        int state_version
        string payload_json
        datetime created_at
    }

    OUTBOX_DELIVERY {
        int sequence FK
        string consumer
        datetime delivered_at
    }

    ASSETS {
        string asset_id PK
        string job_id FK
        string asset_type
        int revision
        string file_path
        string checksum_sha256
        string input_sha256
        int file_size_bytes
        int is_valid
        datetime created_at
    }

    CLAIMS {
        string claim_id PK
        string claim_hash
        string summary
        string verification_status
        datetime first_seen_at
    }
```

**Schema rules (authoritative where the diagram is silent):**
* **Versioned identity:** `research_package_id` and `content_plan_id` are stable identifiers shared by every version of one package or plan. Each version is a row keyed by the composite `(id, version)`. Content plans reference `(research_package_id, package_version)`, deliverables reference `(content_plan_id, plan_version)`, and jobs carry composite foreign keys to both pinned versions.
* **One active job per deliverable:** a partial unique index allows at most one job per `deliverable_id` whose `current_state` is non-terminal. A new plan version creates new deliverables; a terminal job's deliverable may be re-admitted only through explicit human repair (`FAILED` row below).
* **Resume targets:** `held_from_state` records the stage a job left when it entered `HOLD_BUDGET_EXCEEDED` or `HOLD_ELIGIBILITY_REVIEW`, with `hold_reason`; `recovering_from_state` records the interrupted stage when it entered `RECOVERING`. Both are written in the same compare-and-set as the transition and cleared when the job leaves the hold or recovery state.
* **Terminal immutability:** a database trigger rejects any change to `current_state` once it is `PUBLISHED`, `REJECTED`, `FAILED` or `CANCELLED`.
* **Outbox:** `event_outbox` rows are append-only; database triggers reject `UPDATE` and `DELETE`. `sequence` gives total order. `job_id` is null for ResearchPackage/ContentPlan events, which use `entity_type`/`entity_id`. Delivery to consumers (Phase 5 SSE) is tracked only in `outbox_delivery` and never by modifying an event.
* **Workspace lifecycle:** `workspace_cleaned_at` and `workspace_archived_at` are set by compare-and-set on an unchanged `state_version` after the filesystem operation succeeds (§3.2 rule 5).

##### Canonical Job Status Register (authoritative)

| Status | Meaning / setter | Allowed incoming transitions | Allowed outgoing transitions | Failure / recovery |
|---|---|---|---|---|
| `DRAFT_QUEUED` | Created **only** by the production admission transaction for one deliverable of an `APPROVED` ContentPlan whose pinned ResearchPackage version is `APPROVED` and fresh (see Production Admission & Eligibility Guard); Governor/Dispatcher queues and claims. Topic intake and research never create jobs. | Admission; conditional return from `HOLD_BUDGET_EXCEEDED` or `HOLD_ELIGIBILITY_REVIEW` only when `held_from_state = DRAFT_QUEUED` | `RESEARCHING`, `HOLD_BUDGET_EXCEEDED`, `HOLD_ELIGIBILITY_REVIEW`, `CANCELLED` | Durable queue; no duplicate claim; at most one non-terminal job per deliverable |
| `RESEARCHING` | Dispatcher sets; evidence-binding step (no paid calls): copies the pinned package claim set and evidence references into the job workspace and re-checks eligibility. Package research itself runs before admission, outside the job FSM. | `DRAFT_QUEUED`, `RECOVERING`; return from `HOLD_ELIGIBILITY_REVIEW` when `held_from_state = RESEARCHING`, or when an authorized rebind selects this as the earliest affected stage | `SCRIPTING`, `FAILED`, `RECOVERING`, `HOLD_ELIGIBILITY_REVIEW`, `CANCELLED` | Resume valid checkpoint, bounded attempts; any paid reservation attempt here is rejected |
| `SCRIPTING` | Dispatcher sets; Production worker executes | `RESEARCHING`, `RECOVERING`, `REVISION_REQUESTED`; return from `HOLD_BUDGET_EXCEEDED` when `held_from_state = SCRIPTING`; return from `HOLD_ELIGIBILITY_REVIEW` when `held_from_state = SCRIPTING` or an authorized rebind selects this as the earliest affected stage | `VOICING`, `FAILED`, `RECOVERING`, `HOLD_BUDGET_EXCEEDED`, `HOLD_ELIGIBILITY_REVIEW`, `CANCELLED` | Resume or fail after limit |
| `VOICING` | Dispatcher sets; Audio worker executes | `SCRIPTING`, `RECOVERING`, `REVISION_REQUESTED`; return from `HOLD_BUDGET_EXCEEDED` when `held_from_state = VOICING`; return from `HOLD_ELIGIBILITY_REVIEW` when `held_from_state = VOICING` or an authorized rebind selects this as the earliest affected stage | `CAPTIONING`, `FAILED`, `RECOVERING`, `HOLD_BUDGET_EXCEEDED`, `HOLD_ELIGIBILITY_REVIEW`, `CANCELLED` | Resume only hash-valid artifacts |
| `CAPTIONING` | Dispatcher sets; Caption Builder executes | `VOICING`, `RECOVERING`, `REVISION_REQUESTED`; return from `HOLD_BUDGET_EXCEEDED` when `held_from_state = CAPTIONING`; return from `HOLD_ELIGIBILITY_REVIEW` when `held_from_state = CAPTIONING` or an authorized rebind selects this as the earliest affected stage | `ASSET_SELECTION`, `FAILED`, `RECOVERING`, `HOLD_BUDGET_EXCEEDED`, `HOLD_ELIGIBILITY_REVIEW`, `CANCELLED` | Script text remains canonical |
| `ASSET_SELECTION` | Dispatcher sets; Asset Selector executes | `CAPTIONING`, `RECOVERING`, `REVISION_REQUESTED`; return from `HOLD_BUDGET_EXCEEDED` when `held_from_state = ASSET_SELECTION`; return from `HOLD_ELIGIBILITY_REVIEW` when `held_from_state = ASSET_SELECTION` or an authorized rebind selects this as the earliest affected stage | `RENDERING`, `FAILED`, `RECOVERING`, `HOLD_BUDGET_EXCEEDED`, `HOLD_ELIGIBILITY_REVIEW`, `CANCELLED` | Resume validated timeline or approved no-media fallback |
| `RENDERING` | Dispatcher sets; FFmpeg worker executes | `ASSET_SELECTION`, `RECOVERING`, `REVISION_REQUESTED`; return from `HOLD_BUDGET_EXCEEDED` when `held_from_state = RENDERING`; return from `HOLD_ELIGIBILITY_REVIEW` when `held_from_state = RENDERING` or an authorized rebind selects this as the earliest affected stage | `METADATA`, `FAILED`, `RECOVERING`, `HOLD_BUDGET_EXCEEDED`, `HOLD_ELIGIBILITY_REVIEW`, `CANCELLED` | Resume last valid segment checkpoint |
| `METADATA` | Dispatcher sets; metadata/thumbnail worker executes | `RENDERING`, `RECOVERING`, `REVISION_REQUESTED`; return from `HOLD_BUDGET_EXCEEDED` when `held_from_state = METADATA`; return from `HOLD_ELIGIBILITY_REVIEW` when `held_from_state = METADATA` or an authorized rebind selects this as the earliest affected stage | `QC`, `FAILED`, `RECOVERING`, `HOLD_BUDGET_EXCEEDED`, `HOLD_ELIGIBILITY_REVIEW`, `CANCELLED` | Reuse unaffected script/render; present candidate for human review |
| `QC` | Dispatcher sets; QC worker executes | `METADATA`, `RECOVERING`; return from `HOLD_BUDGET_EXCEEDED` when `held_from_state = QC`; return from `HOLD_ELIGIBILITY_REVIEW` when `held_from_state = QC` or an authorized rebind selects this as the earliest affected stage | `PENDING_REVIEW`, `FAILED`, `RECOVERING`, `HOLD_BUDGET_EXCEEDED`, `HOLD_ELIGIBILITY_REVIEW`, `CANCELLED` | Pass requires report and complete review materials |
| `PENDING_REVIEW` | QC-passing job; Review Gate presents | `QC`; `HOLD_ELIGIBILITY_REVIEW` when `held_from_state = PENDING_REVIEW` or `APPROVED` (the latter returns here for fresh human approval) | `APPROVED`, `REVISION_REQUESTED`, `REJECTED`, `HOLD_ELIGIBILITY_REVIEW`, `CANCELLED` | Re-send only if no stored review message; approval callback re-checks eligibility in the same transaction |
| `APPROVED` | Authorized admin callback via Review Gate sets | `PENDING_REVIEW`, `PUBLISH_VERIFICATION_REQUIRED` | `PUBLISHING`, `HOLD_ELIGIBILITY_REVIEW`, `CANCELLED` | No upload until Publisher claims; the claim runs the pre-upload eligibility and rights check (§2.2.2 step 0) |
| `PUBLISHING` | Publisher sets when it starts one resumable upload attempt | `APPROVED` | `PUBLISHED`, `PUBLISH_VERIFICATION_REQUIRED`, `FAILED` only if failure is proven before upload | Never auto-retry insert; any ambiguous result requires reconciliation |
| `PUBLISH_VERIFICATION_REQUIRED` | Publisher/recovery sets; Review Gate requests human resolution | `PUBLISHING` | `PUBLISHED`, `APPROVED`, `REJECTED`, `CANCELLED` | Human confirms URL, confirms no upload then re-approves retry, or abandons |
| `PUBLISHED` | Publisher sets only after remote verification | `PUBLISHING`, `PUBLISH_VERIFICATION_REQUIRED` | terminal | Immutable terminal record |
| `REVISION_REQUESTED` | Authorized admin callback via Review Gate sets | `PENDING_REVIEW` | Earliest affected stage: `SCRIPTING`, `VOICING`, `CAPTIONING`, `ASSET_SELECTION`, `RENDERING`, or `METADATA` | Invalidate only affected downstream artifacts; retain valid checkpoints |
| `REJECTED` | Authorized admin callback via Review Gate sets | `PENDING_REVIEW`, `PUBLISH_VERIFICATION_REQUIRED` | terminal | Never silently queued |
| `CANCELLED` | Authorized administrator sets via cancellation command | `DRAFT_QUEUED`, `RESEARCHING`, `SCRIPTING`, `VOICING`, `CAPTIONING`, `ASSET_SELECTION`, `RENDERING`, `METADATA`, `QC`, `PENDING_REVIEW`, `APPROVED`, `PUBLISH_VERIFICATION_REQUIRED`, `HOLD_BUDGET_EXCEEDED`, `HOLD_ELIGIBILITY_REVIEW` (only states whose outgoing column permits cancellation; ambiguous `PUBLISHING` is excluded until reconciliation) | terminal | Never silently queued |
| `FAILED` | Worker/Dispatcher sets after nonrecoverable failure or exhausted retry limit | `RESEARCHING`, `SCRIPTING`, `VOICING`, `CAPTIONING`, `ASSET_SELECTION`, `RENDERING`, `METADATA`, `QC`, `RECOVERING`, `HOLD_BUDGET_EXCEEDED`; `PUBLISHING` only when failure is proven before upload | terminal; explicit human repair may create a new job | No implicit retry |
| `RECOVERING` | Governor/recovery supervisor sets during startup or in-run worker-loss reconciliation | interrupted active state (`RESEARCHING` through `QC`) | `recovering_from_state` after checkpoint validation, or `FAILED`; an interrupted `PUBLISHING` job never enters `RECOVERING` and moves directly to `PUBLISH_VERIFICATION_REQUIRED` (§2.2.1) | Increment attempt before resume; never recover by pretending upload absent |
| `HOLD_BUDGET_EXCEEDED` | Budget Governor sets when reservation cannot pass caps | `DRAFT_QUEUED`, `SCRIPTING`, `VOICING`, `CAPTIONING`, `ASSET_SELECTION`, `RENDERING`, `METADATA`, `QC` (only states whose outgoing column permits this hold; `RESEARCHING` has no paid call) | `held_from_state` after audited budget release, `CANCELLED`, `FAILED` | Preserve checkpoint; exclude elapsed holds from attempt count |
| `HOLD_ELIGIBILITY_REVIEW` | Governor, Budget Governor, Review Gate or Publisher sets when the eligibility guard fails: plan or package not `APPROVED`/fresh, or (before upload) any used asset is invalid, expired, revoked, in rights review or not cleared for the platform/use | `DRAFT_QUEUED`, `RESEARCHING`, `SCRIPTING`, `VOICING`, `CAPTIONING`, `ASSET_SELECTION`, `RENDERING`, `METADATA`, `QC`, `PENDING_REVIEW`, `APPROVED` | `held_from_state` after eligibility is restored and re-verified (a job held at `PENDING_REVIEW` or `APPROVED` returns to `PENDING_REVIEW` for fresh human approval); earliest affected stage after an authorized rebind to a newly approved plan/package version or asset replacement (revision invalidation applies); `CANCELLED` | Human resolution via authorized Telegram callback only; no paid call, no upload and no automatic retry while held; checkpoints preserved; elapsed hold excluded from attempt count |

Every transition is a `BEGIN IMMEDIATE` compare-and-set on `(current_state, state_version)` and appends one outbox event in the same transaction. `PENDING_REVIEW` requires QC pass plus video, script, cost, metadata, chapters when relevant, and a thumbnail candidate ready for human review. Approval ends at `APPROVED`; only the Phase 4 Publisher moves to `PUBLISHING`. `PUBLISHED` follows verified video and thumbnail outcomes. `REJECTED` and `CANCELLED` are terminal.

The **Allowed outgoing transitions** column is authoritative; the incoming column is derived from it and must agree. `TSK-P1-DB-02` encodes the outgoing column as data and tests that the implementation and this table stay consistent.

##### ResearchPackage & ContentPlan Status Register

Both entities use the same five statuses. Each package version and plan version is an immutable row; edits create a new version. Status changes are `BEGIN IMMEDIATE` compare-and-set writes on `(status, status_version)` with one outbox event, and dependent plan statuses are updated in the same transaction as the package change.

| Status | ResearchPackage meaning | ContentPlan meaning | Allowed outgoing |
|---|---|---|---|
| `DRAFT` | Being assembled/verified by Research; package-level research spend (C1, attributed to `research_package_id`) is allowed | Being built from one `APPROVED` package version; no production jobs | `APPROVED`, `REVOKED` |
| `APPROVED` | Authorized human approval after verification, with no unresolved critical claim; evidence frozen | Authorized human approval (Telegram callback) while its pinned package version is `APPROVED` and fresh, checked in the same transaction; deliverables become admissible | `STALE`, `SUPERSEDED`, `REVOKED` |
| `STALE` | Freshness TTL expired, a source content hash changed, a claim was invalidated, or a refresh was requested | Its package became `STALE`/`SUPERSEDED`, or a plan revision was requested; ineligible immediately | `APPROVED` (package: only by recorded human freshness exception with a new expiry; plan: only by human re-approval while its package is `APPROVED` and fresh), `SUPERSEDED`, `REVOKED` |
| `SUPERSEDED` | A newer version of this package was approved (terminal; retained for audit) | A newer version of this plan was approved (terminal; retained) | terminal |
| `REVOKED` | Evidence or rights withdrawn (terminal; retained); dependent plans become `REVOKED` | Approval withdrawn, or its package was revoked (terminal; retained) | terminal |

`DRAFT`, `STALE`, `SUPERSEDED` and `REVOKED` are all ineligible for production. Job-level targeted revisions (`metadata_only` … `script_revision`) do not change plan status; a change to a deliverable's format, angle or claim set is a plan revision and requires a new approved plan version.

##### Production Admission & Eligibility Guard

Research and preparation (source intake, claim verification, package assembly, plan drafting) run at package/plan level before any job exists and are charged to the package. Expensive production (C2–C8) happens only inside jobs. One guard function is evaluated inside the same `BEGIN IMMEDIATE` transaction as each of these writes, so a concurrent status change cannot slip between check and write. Every freshness and expiry comparison within one transaction uses a single UTC timestamp captured once at the start of that transaction; the database clock is not used for eligibility. The same guard function serves state transitions, admission, the approval callback, the Publisher claim and Budget Governor reservations:
1. **Admission:** creating a `DRAFT_QUEUED` job for a deliverable. Requires the plan version `APPROVED`, its pinned package version `APPROVED`, `now < freshness_expires_at` (an expired package is marked `STALE` in the same transaction and admission fails), and no existing non-terminal job for that deliverable (enforced by the partial unique index). The job pins `research_package_id`, `package_version`, `content_plan_id` and `plan_version`. There is no other job-creation path.
2. **Every stage transition** from `DRAFT_QUEUED` through `QC`, and the `PENDING_REVIEW → APPROVED` approval callback.
3. **Every paid production reservation** by the Budget Governor (COST_CONTROL §2). Because every paid call requires a reservation, no paid production can bypass the approved-plan requirement.
4. **The Publisher claim `APPROVED → PUBLISHING`**, together with the asset rights re-check (§2.2.2 step 0).

On failure the job moves to `HOLD_ELIGIBILITY_REVIEW` with the reason; a reservation is refused. An in-flight call that already holds a reservation may finish and settle, and its output is checkpointed, but the job cannot advance. A held job resumes only after an authorized human action: re-approval of the same plan/package version (stale cases only), or rebinding to a newly approved version, which changes the pinned research input hash so revision invalidation (§2.2.3) re-runs only affected stages.

##### Canonical Task Status Register

| Status | Meaning / setter | Allowed transitions | Failure/recovery |
|---|---|---|---|
| `PENDING` | Dispatcher creates/queues; ready or waiting for dependencies/capacity | `RUNNING`, `SKIPPED`, `CANCELLED` | Durable queue retains it |
| `RUNNING` | Dispatcher claims for one worker | `COMPLETED`, `FAILED`, `CANCELLED` | Timeout/exception isolated to this task; startup marks interrupted run failed, then requeues only within attempt ceiling and from valid checkpoint |
| `COMPLETED` | Owning worker records after output validation/checkpoint | terminal for this revision | Upstream input change invalidates downstream artifact and creates a new revision attempt |
| `FAILED` | Owning worker/Dispatcher records attempt failure | `PENDING` only through bounded retry policy | Exhausted ceiling requires human intervention |
| `SKIPPED` | Dispatcher records explicit inapplicability | terminal | Reason persisted |
| `CANCELLED` | Dispatcher records authorized cancellation | terminal | No implicit requeue |

### 3. Concurrency, Storage & Isolation Model

#### 3.1. Filesystem Layout
To guarantee zero accidental file collisions across parallel workers, the storage layer is strictly partitioned. **Code and runtime data are separated.** The Git repository holds code, configuration, skills, templates and seed data only. All mutable runtime state lives under a configurable `DATA_ROOT`.

**Why:** Windows 11 commonly redirects `Documents` into OneDrive ("Known Folder Move"). OneDrive opening, locking and uploading `factory.db-wal`, `-shm` and multi-GB renders while the backend writes them causes `PermissionError` on rename, conflict copies, and corrupt cloud copies of a live database. It would also upload secrets.

```
<repo>\  (e.g. C:\Users\User\Documents\Projects\GTA6-Content-City\, may be OneDrive-synced)
├── src\  config\  skills\  tests\
├── data\knowledge_base\verified_lore.json   # version-controlled SEED only (imported into the DB)
├── .env.example                              # placeholder names only, no values
└── .gitignore                                # ignores .env*, *.db*, storage\, *.zip snapshots

%DATA_ROOT%\  (default C:\GTA6CF\; never inside OneDrive, a network share, or the repo)
├── db\
│   ├── factory.db              # Primary SQLite database (WAL enabled)
│   ├── factory.db-wal          # Write-ahead log (part of the DB; never copy/delete alone)
│   └── factory.db-shm          # WAL shared-memory index (part of the DB)
├── backups\daily\ weekly\ monthly\   # Verified sqlite3-backup-API snapshots (§2.2.4)
├── cache\                      # TTS audio cache (keyed by SHA-256), URL-hash caches
├── models\                     # faster-whisper / Piper models (pre-provisioned, offline)
├── logs\                       # Rotating backend logs (redacted, §3.4)
├── run\backend.lock  backend.pid     # Single-instance lock & PID (§2.1)
├── secrets\                    # .env, youtube_token.json (excluded from backups & Git)
└── storage\
    ├── shared\                 # READ-ONLY shared assets (read-only file attribute set)
    │   ├── b_roll\             # Rights-registered clips (+ 1080p proxies of 4K sources)
    │   ├── music\  sfx\  fonts\
    ├── workspaces\             # READ-WRITE ISOLATED WORKSPACES
    │   └── job_20261115_001\
    │       ├── inputs\         # Raw topic data & prompt context
    │       ├── script.json     # Generated script and scene timings
    │       ├── voice.mp3       # Synthesized voiceover
    │       ├── alignment.json  # STT timing/pronunciation verification; not canonical text
    │       ├── captions.ass    # Canonical script text, aligned and profile-styled
    │       ├── timeline.json   # Asset usage and visual coverage by segment
    │       ├── qc_report.json  # Machine-readable quality gate results
    │       ├── render_public\  # Hard links to the approved shared clips for this job only
    │       ├── raw_render.mp4  # Staged FFmpeg output
    │       ├── master.mp4      # Final mastered video
    │       ├── preview.mp4     # 480p Telegram preview
    │       ├── logs\           # Per-task child-process stdout/stderr logs
    │       └── superseded\r{n}\  # Invalidated artifacts from earlier revisions (§2.2.3)
    └── published\              # Archive of published masters (checksummed, copied off-device)
```

**`DATA_ROOT` validation at startup** (stdlib only; the backend refuses to start on failure):
* The path is absolute, local (not UNC `\\server\...`, not a mapped network drive), validated/resolved against the local `DATA_ROOT`. Do not impose a character-set or length limit unless a demonstrated Windows/tool constraint requires it; test long and non-ASCII paths on the actual host.
* The path is not inside any of the `%OneDrive%`, `%OneDriveConsumer%` or `%OneDriveCommercial%` directories, and not inside the repository.
* The volume is NTFS (needed for hard links and reliable locking), checked with `ctypes` `GetVolumeInformationW`.
* At least the configured global minimum is free, checked with `shutil.disk_usage`; each render additionally reserves its measured profile-specific scratch/output disk requirement. The default minimum is not a guarantee that a Long-form job fits.
* **Required host limits fail closed.** The settings loader treats the global free-space floor, `MAX_RECOVERY_ATTEMPTS`, worker/heavy-media concurrency, and each enabled profile's stage timeouts and disk reservation as required, finite, positive values. A missing, zero, negative, non-numeric or unbounded value refuses startup for global limits, and disables dispatch for the affected profile (its jobs stay queued) for profile limits. Values come from host measurements recorded by `TSK-P1-HOST-10`; this document sets no unmeasured numeric threshold. A disk reservation that cannot be satisfied at dispatch leaves the job queued rather than starting the stage.

The repository's versioned `skills/` files are required local inputs. Startup checks that the configured skills are present, readable and hydrated; workers do not trigger cloud retrieval or accept placeholder files during a job. Keep the checkout locally available even when the repository's parent folder is OneDrive-managed.

Documents and tasks that refer to `storage/...` or `data/factory.db` mean the corresponding paths under `%DATA_ROOT%`.

#### 3.2. Worker Isolation & File Safety Rules
1. **Application-Level Scoped Workspaces:** A worker assigned to `job_id` is granted write permissions **strictly inside** `%DATA_ROOT%\storage\workspaces\{job_id}\`. (Hardened OS-level containerization is an optional future enhancement; child processes are constrained by receiving only workspace-relative output paths and running with `cwd` set to the workspace.)
2. **Windows Path Validation:** Rejecting `../` alone is insufficient on Windows. Every path from configuration, a manifest, or model output passes one validator:
   - `job_id` must match `^job_\d{8}_\d{3,}$`. Asset file names must match `^[A-Za-z0-9_.-]{1,64}$` and contain no `:`, which blocks NTFS alternate data streams (`file.mp4:evil`) and drive-relative paths (`C:foo`).
   - Reject reserved device names (`CON`, `PRN`, `AUX`, `NUL`, `COM1`–`COM9`, `LPT1`–`LPT9`, with or without extension), names ending in a dot or space, and the prefixes `\\?\`, `\\.\` and `\\server\`.
   - Resolve, then contain: `p = (base / rel).resolve(strict=False)`; require `os.path.normcase(str(p)).startswith(os.path.normcase(str(base.resolve())) + os.sep)`. `Path.is_relative_to` is acceptable on resolved, normcased paths. This handles case-insensitivity and `..`.
   - Refuse to follow reparse points (symlinks and junctions) inside workspaces: `os.lstat(p).st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT` must be 0. (Python 3.11 has no `Path.is_junction()`; that arrives in 3.12.)
3. **Read-Only Shared Assets:** Media in `storage\shared\` can only be read. Defense in depth:
   - (a) Only the media intake command (`TSK-P2-MED-04`) writes there; workers have no code path that writes to it.
   - (b) Intake sets the read-only attribute on every file (`os.chmod(path, stat.S_IREAD)`, which maps to `FILE_ATTRIBUTE_READONLY` on Windows).
   - (c) The FFmpeg renderer receives clips through **hard links** (`os.link`, same NTFS volume) in the job's `render_public\` folder, created only for clips that pass the rights gate. Hard links share the file record, so the read-only attribute protects the original as well. Cleanup removes the link, never the shared file.
4. **Atomic Writes (Windows-safe staging):**
   - **Same directory, correct extension.** Write to `<stem>.tmp-<8 hex><suffix>` in the *same directory* as the target, e.g. `master.tmp-3f2a9c1d.mp4`. A temp file on another volume would make the rename non-atomic. FFmpeg chooses the container and codec from the extension, so `master.mp4.tmp` would fail with "Unable to find a suitable output format".
   - **Durability:** For Python-written files: `f.flush()` then `os.fsync(f.fileno())` before closing. For files written by a child process: after it exits, open the file `r+b` and `os.fsync` it. (Windows cannot `fsync` a directory; NTFS journaling covers the rename metadata.)
   - **Verify, then replace:** Check the checksum and/or `ffprobe` first, then call `os.replace(tmp, target)`. **Never `os.rename`**, which raises `FileExistsError` on Windows when the target exists.
   - **Locked-target retry:** If `os.replace` raises `PermissionError` (WinError 5, 32, or 33: target opened by Defender, the Search indexer, the Telegram uploader, or a media player), retry with backoff (50ms doubling, at most 8 attempts, about 6s total). If it still fails, leave the verified temp file in place, mark the task `FAILED` with `target_locked`, and let the normal retry policy handle it. A verified output is never deleted because of a lock.
   - **Text encoding:** All text and JSON files are written with `encoding="utf-8"` (JSON with `ensure_ascii=False`). Python 3.11 on Windows otherwise defaults to the ANSI code page (cp1252) and fails or garbles on curly quotes and emoji.
5. **Safe Cleanup & Archiving:**
   - Cleanup deletes only from an allowlist inside a validated workspace: `*.tmp-*`, `frames\`, `render_public\` (links), and `logs\` older than retention.
   - Cleanup removes only the canonical `frames\` and `render_public\` directories at the job root and directly under each `deliverables\{deliverable_id}\`; same-named nested user directories are preserved.
   - `ARCHIVED` means read-only and retained. Physical deletion occurs only through a separately configured retention pass. No default retention duration is implied; until retention settings are configured, existing archives are preserved.
   - Script, voice segments, alignment, ASS captions, timeline, QC report, master and preview artifacts remain in the archive until that separately configured retention pass.
   - Cleanup never runs on a job in an active state or in `PENDING_REVIEW`/`PUBLISHING`.
   - Cleanup and archival read the job's **committed** state from the database through a `JobStateSource` port and refuse unless it is `PUBLISHED`, `REJECTED`, `FAILED` or `CANCELLED`. A caller-supplied state string is never accepted as proof that a job is terminal. The port lives in a module that imports neither the database layer nor the workspace module, so neither imports the other. Terminal states are immutable (§2.4 schema rules), so the committed state cannot change while the filesystem operation runs and no write transaction is held during file I/O. After the filesystem operation succeeds, the database records `workspace_cleaned_at` or `workspace_archived_at` by compare-and-set on the unchanged `state_version`.
   - Windows deletion operations must be narrowly scoped to validated owned paths; read-only shared assets and protected recovery artifacts are never made writable or removed by workspace cleanup. Remaining failures are logged and retried only by the applicable cleanup/retention operation.
6. **OS-Level File Locking:** Where shared state must be updated (knowledge base import, intake), workers acquire an exclusive `filelock.FileLock` with a 5-second timeout. In-process mutual exclusion (the render slot, the DB writer) uses `asyncio` primitives, not file locks.
7. **Antivirus Interaction:** Windows Defender real-time scanning can briefly lock new media files; this is handled by the retry in rule 4. Adding Defender exclusions is a **user decision** with a security trade-off. If the operator chooses to, exclude only `%DATA_ROOT%\db\` (recommended by SQLite performance practice), never `storage\shared\` or intake folders that receive third-party media.

#### 3.3. Child Process Execution Model (Windows 11)
External tools (FFmpeg/FFprobe and whichever one selected STT/TTS path requires a subprocess) run through **one** subprocess helper. This fixes how processes start, how output is captured, how timeouts work, and how processes are killed.

1. **No shell and no `.cmd` shims.** Use an absolute `.exe` and an argument array. Windows calls `CreateProcessW` directly; POSIX calls `subprocess.Popen(..., shell=False)`. Executables are resolved once at startup with `shutil.which` or configuration. `.cmd`/`.bat` shims are rejected.
2. **Arguments carry paths, never content.** Topic text, script text and props are written to UTF-8 JSON files in the workspace, and only the file path is passed. This also avoids the 32,767-character command-line limit.
3. **Output handling (no pipe deadlocks).** `stdin=subprocess.DEVNULL`. `stdout` and `stderr` are redirected to files in `workspaces\{job_id}\logs\{task}.log`; pipes that nobody reads are never used. Log files are decoded with `encoding="utf-8", errors="replace"`.
4. **Process-tree containment (per-task Job Objects).** For each Windows child, create a private Job Object with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` and include it in the documented `PROC_THREAD_ATTRIBUTE_JOB_LIST` on `CreateProcessW` with `CREATE_SUSPENDED`. Windows associates the process with the job as part of process creation; the primary thread is resumed only after creation succeeds. This avoids both execution-before-containment and an uncontained suspended-process gap if the backend exits during launch. Descendants inherit the job. If creation or resume fails, terminate the suspended child and close its handles; fail closed.
5. **Per-task cleanup (watchdog, timeout, cancellation, normal exit).** Keep exact process and job handles. Terminate the job, await the direct process, and close the job on timeout, cancellation, shutdown, and normal completion; normal cleanup also removes descendants left after the direct child exits. Closing the job is the final kill-on-close guarantee. Blocking termination and waits run in a worker thread, and cleanup errors are surfaced rather than abandoned.
6. **Event-loop independence.** The helper waits using `asyncio.to_thread` around native handle waits on Windows and `Popen.wait` on POSIX, so it works under both Proactor and Selector loops (§2.1).
7. **Never kill unrelated processes.** No process-image-name search is used. Task cleanup operates only on the per-task Job Object and exact process handle; operators stop the backend by its recorded PID.
8. **Heavy-media slot and fair scheduling.** A single measured heavy-media slot protects host memory. A priority scheduler provides bounded service for both Shorts and Long-form so neither format can starve; local STT may use the slot.
9. **Per-stage timeouts and storage reservations** are configurable and based on Windows measurements. Long-form render limits must be finite before production. Model provisioning happens separately from timed jobs.

**Tool-specific rules:**
* **FFmpeg / FFprobe:**
  - Always pass `-hide_banner -nostdin -y -loglevel error`. Without `-y` and `-nostdin`, an existing output file triggers an interactive `Overwrite? [y/N]` prompt that hangs until the watchdog fires.
  - Output always goes to a staged `*.tmp-*.mp4` (§3.2 rule 4), and `-progress <file>` can be used for progress events.
  - Inputs (voice, music, each SFX) are passed with `-i` and referenced by stream index in `-filter_complex`. Windows paths are never embedded inside filtergraph strings, because `:` and `\` are filtergraph metacharacters. If a filter must take a file name, run with `cwd` set to the workspace and pass a relative name with forward slashes.
* **Whisper (`faster-whisper`):**
  - Runs in a **separate Python child process** (`python -X utf8 -I -m src.media.whisper_worker --audio voice.mp3 --out captions.tmp-xxxx.json`) through the same helper. It does not run inside the backend process. Reasons: CTranslate2 inference blocks for seconds, and a native crash such as a missing CUDA/cuDNN DLL, which is common on Windows, would otherwise kill the FastAPI backend and the review gateway with it.
  - Models load from `%DATA_ROOT%\models` (`download_root`), with `HF_HUB_OFFLINE=1` after provisioning and `HF_HUB_DISABLE_SYMLINKS_WARNING=1`.
  - The default device is `cpu` with `compute_type=int8`; CUDA is opt-in after a provisioning smoke test.
* **FFmpeg:** Use argument arrays, explicit input/stream indexes, staged output with correct extension, `-y -nostdin`, and no Windows file paths inside filtergraphs.
* **Environment for all children:** `PYTHONUTF8=1` and `PYTHONIOENCODING=utf-8` for Python children. An explicit allowlisted `env` is passed, so secrets such as the Telegram token and API keys are **not** inherited by FFmpeg, Node or Whisper.

#### 3.4. Secrets & Credential Handling
* **Storage:** Secrets live in `%DATA_ROOT%\secrets\.env`, loaded with `python-dotenv` into Pydantic `BaseSettings` fields typed as `SecretStr`. The repository contains only `.env.example` with placeholder names. `.gitignore` ignores `.env`, `.env.*` (except the example), `*.db*`, `secrets/`, `storage/` and `*.zip`, so Phase snapshots taken from the working tree cannot carry secrets. Snapshots should be produced with `git archive`, which includes only tracked files.
* **File protection:** `%DATA_ROOT%\secrets\` sits outside OneDrive and outside backups. Restricting its NTFS ACL to the current user is recommended as a one-time **manual operator step**; the application does not change ACLs.
* **OAuth tokens:** `youtube_token.json` (refresh token) is written with the atomic staging pattern (§3.2 rule 4) on every refresh. A crash mid-write would otherwise corrupt the only refresh token and silently disable publishing. The previous token file is kept as `youtube_token.prev.json` until the new one is verified by a successful API call.
* **Log redaction:**
  - Telegram bot tokens appear inside request URLs (`/bot<token>/`), and `httpx` logs request URLs at INFO. Set `logging.getLogger("httpx")` and `("httpcore")` to `WARNING`.
  - Install a root-logger `logging.Filter` that masks the patterns `bot\d+:[A-Za-z0-9_-]{30,}`, `Bearer\s+\S+`, `(?i)(api[_-]?key|token|secret|password)=\S+`, and `upload_id=\S+`.
  - Exception tracebacks pass through the same filter.
  - `event_outbox.payload_json` must never contain secrets or `upload_session_uri`.
* **Review gateway authorization:** Every Telegram update, including **callback queries** and not only messages, is checked against `ADMIN_TELEGRAM_USER_ID` (`update.effective_user.id`) before any handling.

---

### 4. Rendering and Speech Pipeline Decisions

FFmpeg is the only MVP media-rendering path, using simple reusable templates. It handles cutting/concatenation, scaling/cropping, audio mixing, subtitles, overlays, transitions, encoding and final MP4 generation. Benchmark repeat runs on the actual Windows 11 host; do not promise performance before evidence. Verify the exact FFmpeg build and optional linked components because license obligations depend on configuration.

FFmpeg is the only MVP renderer. Its build must include subtitle filter and libass/font support required by the selected ASS styles; host qualification renders a subtitle fixture with the actual installed fonts. A different renderer requires a later decision based on a measured unmet requirement.

Use one TTS and one STT path. TTS selection and a measurable voice-quality result are prerequisites to Phase 3 completion. Piper engine is GPL-3.0-or-later and each voice needs its own license/model-card and lineage review. EdgeTTS is excluded pending endpoint commercial-rights and reliability verification. Compare faster-whisper against Groq-hosted Whisper; local faster-whisper is selected only after Windows hardware, RAM, accuracy, word timestamp and speed benchmarking. Transcribe only material the project may process; no third-party caption scraping.

### 5. Asynchronous Media Pipeline Flow

The end-to-end media production flow is orchestrated as a sequential state pipeline:

```mermaid
sequenceDiagram
    autonumber
    participant CHQ as Central HQ
    participant RC as Research Corp
    participant MR as AI Model Router
    participant TTS as TTS Engine
    participant WH as Whisper Engine
    participant FF as FFmpeg
    participant TG as Telegram Bot
    participant YT as YouTube Data API

    CHQ->>RC: Research authorized sources
    RC->>RC: Build versioned ResearchPackage and evidence graph
    RC-->>CHQ: Human-approved ContentPlan with Shorts/Long-form deliverables
    CHQ->>CHQ: Admission guard: one job per deliverable only if plan and fresh package are APPROVED
    CHQ->>MR: Generate profile-specific script or Long-form outline
    MR-->>CHQ: Script with claim IDs and scenes/chapters
    CHQ->>TTS: Synthesize voice by segment
    TTS-->>CHQ: Voice segments and chapter checkpoints
    CHQ->>WH: Align timing and verify pronunciation
    WH-->>CHQ: Timing/pronunciation data; script remains canonical
    CHQ->>FF: Render profile-specific segments and master from ASS/timeline
    FF-->>CHQ: Video, thumbnail candidate and metadata
    CHQ->>CHQ: QC stage writes qc_report.json
    CHQ->>TG: Send preview, script, QC, costs, metadata and thumbnail
    TG-->>CHQ: Admin reviews and explicitly approves with privacy choice
    CHQ->>CHQ: Re-check eligibility and asset rights/expiry, then conditional transition APPROVED -> PUBLISHING (+ publish_marker)
    CHQ->>YT: Explicit privacy + resumable video upload
    YT-->>CHQ: Wait for processing, then upload and verify thumbnail
    CHQ->>CHQ: Transition to PUBLISHED after video/thumbnail verification
    Note over CHQ,YT: Reconcile ambiguous existing session; never blindly insert a duplicate
```

---

### 6. Event Persistence & Streaming Architecture for Babylon.js (Phase 5)

#### 6.1. Phase 1 Persistent Event Outbox
From Phase 1 onward, every backend state transition writes an immutable `AgentCityEvent` directly to the SQLite `event_outbox` table in the same transaction. Events are append-only (triggers reject `UPDATE`/`DELETE`) and ordered by `sequence`. Consumer delivery is recorded separately in `outbox_delivery`, so marking an event delivered never modifies it. This decouples business logic from external transports and guarantees an audit trail.

#### 6.2. Phase 5 Real-Time Transport: Server-Sent Events (SSE)
Real-time streaming to the Babylon.js client is **implemented in Phase 5 only**:
* **Transport Selection: Server-Sent Events (SSE) over WebSocket.**
  - *Rationale:* The 3D City view is a **purely unidirectional consumer** (backend events streaming to client visual nodes). SSE operates over standard HTTP/HTTPS (`/api/v1/events/stream`), supports native browser auto-reconnect, traverses firewalls and proxies without custom protocols, and avoids WebSocket bi-directional connection management overhead.
* **Event Schema Specification:**

```json
{
  "event_id": "evt_20261115_984321",
  "timestamp": "2026-11-15T15:45:00.000Z",
  "department_id": "production_corp",
  "agent_id": "script_synthesizer_01",
  "job_id": "job_20261115_001",
  "event_type": "TASK_STARTED",
  "status": "RUNNING",
  "metadata": {
    "action": "SYNTHESIZING_SCRIPT",
    "topic": "GTA VI Vice City Port Gellhorn Map Size",
    "model_routed": "groq/catalog_model_id",
    "progress_pct": 25
  }
}
```

#### 6.3. Decoupling Invariants
1. **Strict View Layer:** The Babylon.js client is a pure subscriber. It maintains an internal 3D scene representation and state machine reflecting incoming events.
2. **Zero Upstream Dependency:** If the 3D client disconnects, encounters WebGL context loss, or crashes, the Python backend continues job processing without interruption.
3. **No Fake Animations:** If an agent avatar is walking between buildings in the 3D city, it is because a job transferred from Research Corp to Production Corp in SQLite. If no jobs are active, avatars sit at their desks in the idle state.

---

### 7. Human-in-the-Loop Gateway (Telegram Bot)

Human review is enforced at the distribution boundary. The Telegram Bot provides:
* **Interactive Approvals:** Each completed video sends a compressed preview clip (<50MB Telegram limit) accompanied by title, description, tags, viral score, and production cost.
* **Inline Keyboards & Canonical State Transitions:**
  - `[ Approve & Publish ]` -> Prompts for explicit privacy status (`[ Unlisted (Default) ]`, `[ Public ]`, `[ Private ]`) -> Transitions Job state from `PENDING_REVIEW` to `APPROVED`. Phase 4 Publisher separately claims `APPROVED` and begins `PUBLISHING`.
  - `[ Request Revision ]` -> Prompts admin for revision type (`metadata_only`, `thumbnail_only`, `rerender`, `chapter_specific`, `script_revision`) and feedback -> Transitions job to `REVISION_REQUESTED`, then requeues only the earliest affected stage.
  - `[ Reject & Archive ]` -> Transitions Job state from `PENDING_REVIEW` to `REJECTED`, logs reason, and flags workspace for archiving.
* **Atomic, Idempotent Callback Handling (prevents double approval and duplicate uploads):**
  1. **Encoded expectations.** `callback_data` encodes `action`, `job_id`, and the `state_version` the card was rendered for (e.g. `apv:job_20261115_001:7`), within Telegram's 64-byte limit.
  2. **Approval is two clicks, one transition.** `[ Approve & Publish ]` changes **no** state; it only replaces the keyboard with the privacy options. The privacy click performs the single conditional transition `PENDING_REVIEW → APPROVED` (compare-and-set on `current_state` and `state_version`, §2.2), recording `approved_by` (Telegram user ID) and `privacy_status` in the same transaction.
  3. **Losers do nothing.** A duplicate tap, a stale card, a re-delivered update after a bot restart, or a race with `[ Reject ]` gets `rowcount == 0`. The handler then answers the callback with "Already processed: <current state>" and performs no side effects.
  4. **Side effects happen only after commit.** Publishing is triggered only by a supervisor that observes `APPROVED`, never directly from the callback handler.
  5. **Clean up the card.** After any successful transition the bot edits the card to remove its keyboard, and `answerCallbackQuery` is always called so the Telegram client stops retrying.
  6. **Authorize first.** The sender check (§3.4) runs before any of the above.
* **Publish Verification Card:** For `PUBLISH_VERIFICATION_REQUIRED` jobs (§2.2.2), the bot sends `[ Video is live: enter URL ]`, `[ Not uploaded: retry upload ]` and `[ Abandon ]`, with the same compare-and-set rules. "Retry upload" generates a new `publish_marker`.
* **Administrative Commands:**
  - `/status` — Displays active jobs, queue depth, and health of worker pools.
  - `/budget` — Displays daily spend (vs $1.50 cap), monthly spend (vs $50.00 cap), and remaining balance.
  - `/force_trigger [topic]` — Manually initiates a high-priority breaking news job.

---

### 8. External Integration Boundaries & Tool Separation

* **Make.com Restriction:** Make is strictly restricted to secondary webhook fanouts (e.g., copying published video links to Notion or Discord). **Make must never orchestrate core pipelines, handle file blobs, or execute AI logic.**
* **Development vs Runtime Tools:** IDE coding assistants (Antigravity, Codex, Claude Code) are developer-time authoring tools only. Production runtime uses direct, programmatically authenticated HTTP clients against the `AIModelRouter`.
