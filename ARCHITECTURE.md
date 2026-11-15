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
        MRR[(Media Rights Registry Table)]
        FS[Filesystem Asset Depot / Shared Storage]
    end

    subgraph Execution & Worker Sandbox Pool
        W1[Worker 1: Research Corp Ingestion Worker]
        W2[Worker 2: Script Synthesis & Audio Worker]
        W3[Worker 3: Video Compositor Worker]
        W4[Worker 4: Publishing & Telemetry Worker]
    end

    subgraph External Service Gateways
        ROUTER[Configurable AI Model Router]
        TTS[TTS Engine: Online EdgeTTS / ElevenLabs / Offline Piper]
        RENDER[Remotion Video Renderer]
        FFMPEG[FFmpeg & Whisper Subsystem]
        SOCIAL[YouTube Data API v3 - Quota Bucketed / TikTok]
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
    W3 <--> RENDER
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
* **Event-Loop-Independent Subprocesses:** To remove the dependency on the Proactor event loop entirely, all child processes are launched through one helper (§3.3) that uses `subprocess.Popen` plus `await asyncio.to_thread(proc.wait, timeout)`. This works under both Proactor and Selector loops. Startup logs the active loop class for diagnostics.
* **Single-Instance Lock:** On startup the backend acquires an exclusive `filelock.FileLock(%DATA_ROOT%\run\backend.lock)` with `timeout=0` and exits with a clear error if it is held. On Windows `filelock` uses `msvcrt.locking`, which the OS releases automatically when the process dies, so a crash never leaves a stale lock. The backend PID is written to `%DATA_ROOT%\run\backend.pid` so operators can stop exactly this process (`taskkill /PID <pid> /T`), never by image name.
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
* **Migration Safeguard:** All schema definitions utilize SQLAlchemy 2.0 / Alembic models (SQLite migrations use `render_as_batch=True` and are preceded by a verified backup, §2.2.4). If write throughput or multi-host distribution requires it in Phase 5+, the data layer switches to PostgreSQL by updating the connection string without rewriting business logic.

##### 2.2.1. Durable Job Recovery After Restarts
Job persistence is decoupled from in-memory task runners. With `synchronous = FULL`, committed transitions survive crashes and power loss. However, **work in progress at crash time is uncertain**, so recovery must be conservative. On startup, after acquiring the single-instance lock and before any supervisor starts, the backend runs a recovery reconciliation sweep:
1. **Orphaned processes:** Reads `tasks.child_pid` / `tasks.child_started_at` for tasks in `RUNNING`. If a live process with that PID *and* matching creation time exists, it terminates that process tree (§3.3). PID matching alone is insufficient because Windows reuses PIDs.
2. **Orphaned temp files:** Deletes `*.tmp-*` files inside `%DATA_ROOT%\storage\workspaces\*\` (only ones matching the staging naming pattern from §3.2).
3. **Interrupted tasks:** Marks `RUNNING` tasks `FAILED` with `error_message = 'interrupted_by_restart'`.
4. **Job classification by state:**

   | State at crash | Recovery action |
   |---|---|
   | `DRAFT_QUEUED`, `HOLD_BUDGET_EXCEEDED`, `PENDING_REVIEW`, `PUBLISH_VERIFICATION_REQUIRED` | Left in place. `PENDING_REVIEW` re-sends the review card only if `review_message_id` is NULL. `PUBLISH_VERIFICATION_REQUIRED` re-sends its alert. |
   | `RESEARCHING`, `SCRIPTING`, `VOICING`, `RENDERING`, `RECOVERING` | Counts as a recovery attempt (step 5), then resumes from the last **valid** checkpoint (§2.2.3). |
   | `APPROVED` | No upload has started (the upload marker is written in the `APPROVED → PUBLISHING` transition, §2.2.2). Safe to requeue for publishing. |
   | `PUBLISHING` | **Never** retried automatically. Goes to upload reconciliation (§2.2.2). |
   | Terminal (`PUBLISHED`, `REJECTED`, `FAILED`) | No action. |
5. **Bounded recovery attempts (poison-job protection):** In the same `BEGIN IMMEDIATE` transaction that moves a job to `RECOVERING`, the sweep increments `jobs.recovery_attempts`. Because the counter is committed *before* any resumed work starts, a job that crashes the whole host (OOM, native crash) still consumes an attempt each time. If `recovery_attempts` exceeds `MAX_RECOVERY_ATTEMPTS` (default 2), the job goes to `FAILED` with reason `recovery_limit_exceeded` and a Telegram alert, and it is never requeued automatically. Watchdog retries (task-level `retry_count`) and restart recoveries share this ceiling: a job gets at most 3 total execution attempts per stage.
6. **Checkpoint preservation:** Recovery never deletes valid checkpoints. Only artifacts that fail validation (§2.2.3) are moved to `superseded/` (not deleted) before resuming.

##### 2.2.2. Publishing Idempotency & Upload Reconciliation
`videos.insert` is **not idempotent**: repeating it creates a second YouTube video and consumes another call from the 100/day bucket. The publishing protocol is therefore:
1. **Marker before bytes.** The `APPROVED → PUBLISHING` transition generates `publish_marker = "cf:{job_id}:{uuid4}"` and stores it in `jobs` in the same transaction. The marker is embedded in the video description (final line) and as a private tag, so the upload can be found later.
2. **Resumable upload only.** Uploads use the YouTube resumable upload protocol. The session URI is persisted to `jobs.upload_session_uri` (treated as a secret; never logged) **before** the first byte is sent, and `upload_bytes_confirmed` is updated as chunks are acknowledged.
3. **On success,** the response `video_id` is committed with `PUBLISHING → PUBLISHED` in one transaction, then the URL is verified.
4. **On crash or ambiguous failure** (timeout, connection reset, 5xx after the final chunk), the job is **not** re-uploaded. Reconciliation runs:
   - a. If `upload_session_uri` exists, query its status (`PUT` with `Content-Range: bytes */{size}`). `200/201` → upload completed: record the `video_id` and go to `PUBLISHED`. `308` → resume from the confirmed byte offset with the same session. `404/410` → session expired or unknown: continue to (b).
   - b. Search the channel's uploads playlist (`playlistItems.list`, 1 unit from the default pool, not the `search.list` bucket) for the `publish_marker` in recent items.
   - c. Exactly one match → record its `video_id` and go to `PUBLISHED`. Multiple matches → go to `PUBLISH_VERIFICATION_REQUIRED` (a duplicate exists; the human deletes the extra one).
   - d. No match → **still uncertain**, because newly uploaded videos can take minutes to show up in listings. Go to `PUBLISH_VERIFICATION_REQUIRED` and send a Telegram card with buttons `[ Video is live: enter URL ]`, `[ Not uploaded: retry upload ]`, `[ Abandon ]`.
5. **A new `videos.insert` is only issued after an explicit human click** confirming no upload exists, and it always uses a new `publish_marker`. Automatic retries are limited to resuming an existing session.

##### 2.2.3. Checkpoint Integrity & Revision Invalidation
A checkpoint is valid only if **all** of the following hold. "The file exists" is never sufficient.
1. An `assets` row exists with `is_valid = 1` for `(job_id, asset_type, revision)`.
2. The file's SHA-256 matches `assets.checksum_sha256` and its size matches `file_size_bytes`.
3. `assets.input_sha256` equals the hash of the upstream inputs that produced it, recomputed now. Examples: `voice.mp3` stores the SHA-256 of the exact voiceover text plus the TTS provider/voice ID; `captions.json` stores `voice.mp3`'s checksum; `raw_render.mp4` stores the hash of `script.json` + `captions.json` + `b_roll_manifest.json` + the template version.
4. Media artifacts additionally pass an `ffprobe` sanity check (container opens; duration within ±0.5s of the expected value).

Dependency chain: `script.json → voice.mp3 → captions.json → raw_render.mp4 → master.mp4 → preview.mp4`.

**Revision invalidation:** When a job moves to `REVISION_REQUESTED`, the same transaction increments `jobs.revision` and sets `is_valid = 0` on every asset downstream of `script.json`. The worker then **moves** (not deletes) those files to `workspaces/{job_id}/superseded/r{old_revision}/` before `SCRIPTING` restarts. A stale `voice.mp3` from an earlier script can therefore never be reused, while earlier work stays inspectable until archival cleanup.

##### 2.2.4. Backup, Verification & Retention
Copying `factory.db` with the file system is **not** a valid backup under WAL: committed data may still be in `-wal`, and copying a live file produces torn pages.
* **Method:** The backend's own maintenance task uses the stdlib online backup API, `sqlite3.connect(src).backup(dst_conn, pages=1024, sleep=0.05)`, which produces a consistent snapshot while writers continue. `VACUUM INTO` is an acceptable alternative for manual use.
* **Procedure:**
  1. Back up to `%DATA_ROOT%\backups\daily\factory_YYYYMMDD_HHMM.tmp-<token>.db`.
  2. On the copy, run `PRAGMA integrity_check` (must return exactly `ok`), then `PRAGMA foreign_key_check` (must return no rows), and compare row counts of `jobs` and `cost_ledger` against the source.
  3. Close the copy, `fsync` it, and `os.replace` it to its final name. A backup that fails verification is deleted and raises a Telegram alert. The last good backup is never overwritten.
* **Schedule:** Daily at a quiet hour; immediately before every Alembic migration; and on demand via `/backup` (Telegram).
* **Rotation:** Keep 7 daily, 4 weekly (Sunday's daily is promoted), and 6 monthly backups. Rotation deletes only files matching the exact backup naming pattern inside `%DATA_ROOT%\backups\`.
* **Off-device retention:** After verification, the newest daily backup is copied to a second physical device (`BACKUP_OFFSITE_DIR`, e.g. an external drive or NAS share). A copy to a cloud-synced folder is acceptable **for closed, verified backup files only**, never for the live database. The off-site copy keeps the latest 7 daily and 6 monthly backups. Backups contain job metadata and upload session URIs but no API keys (§3.4).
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
    JOBS ||--|{ TASKS : contains
    JOBS ||--o{ ASSETS : produces
    JOBS ||--o{ COST_LEDGER : incurs
    JOBS ||--o{ MEDIA_RIGHTS_REGISTRY : records
    JOBS ||--o{ EVENT_OUTBOX : dispatches
    CLAIMS ||--o{ TOPICS : references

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
        string current_state
        int state_version
        int revision
        int recovery_attempts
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
        string provider
        string model
        int tokens_input
        int tokens_output
        float cost_usd
        datetime logged_at
    }

    MEDIA_RIGHTS_REGISTRY {
        string media_id PK
        string job_id FK
        string source_url
        string creator
        string timestamps
        string rights_basis
        string permission_evidence
        string allowed_platforms
        datetime expiry
        datetime created_at
    }

    EVENT_OUTBOX {
        string event_id PK
        string job_id FK
        string department_id
        string agent_id
        string event_type
        string payload_json
        datetime created_at
        datetime dispatched_at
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

##### Canonical Job Status Register
The system enforces one authoritative list of Job states:
* `DRAFT_QUEUED`: Topic approved, awaiting worker pick-up.
* `RESEARCHING`: Harvesting claims and verifying lore.
* `SCRIPTING`: Synthesizing script and timing visual cues.
* `VOICING`: Synthesizing audio and extracting Whisper timestamps.
* `RENDERING`: Remotion video composition underway.
* `PENDING_REVIEW`: Master preview ready; dispatched to Telegram Bot for human review.
* `APPROVED`: Human admin approved video and selected target privacy.
* `PUBLISHING`: Video being transmitted via YouTube Data API v3.
* `PUBLISHED`: Successfully uploaded, URL verified, metrics initialized.
* `REVISION_REQUESTED`: Human requested script/edit changes; returns to `SCRIPTING`.
* `REJECTED`: Human discarded topic/render; workspace marked for archiving.
* `FAILED`: Terminal error after retries exhausted; requires developer inspection.
* `RECOVERING`: Process restart reconciliation in progress; recovering checkpoint.
* `HOLD_BUDGET_EXCEEDED`: Daily or monthly spend cap reached; job queued on financial hold.
* `PUBLISH_VERIFICATION_REQUIRED`: Upload outcome is uncertain (crash or ambiguous failure during `PUBLISHING`, or duplicate markers found). Automatic uploads are blocked until a human confirms the outcome via Telegram (§2.2.2).

**Schema field notes (Phase 1 additions):**
* `jobs.state_version`: compare-and-set counter for conditional transitions (§2.2).
* `jobs.revision`: incremented on each `REVISION_REQUESTED`; scopes asset validity (§2.2.3).
* `jobs.recovery_attempts`: poison-job ceiling (§2.2.1).
* `jobs.review_message_id`: Telegram message of the active review card; prevents duplicate cards after restart.
* `jobs.publish_marker`, `upload_session_uri`, `upload_bytes_confirmed`, `youtube_video_id`: upload reconciliation (§2.2.2). `upload_session_uri` is sensitive and is excluded from logs and events.
* `tasks.child_pid` + `child_started_at`: identify orphaned child processes safely despite Windows PID reuse.
* `assets.input_sha256`, `assets.revision`, `assets.is_valid`: checkpoint integrity (§2.2.3).
* Timestamps are stored in UTC (ISO-8601 `Z`) everywhere, so SQL windows such as `datetime('now','-24 hours')` match application-written values.

##### Canonical Task Status Register
* `PENDING`: Task queued, dependencies unresolved.
* `RUNNING`: Actively processing inside worker sandbox.
* `COMPLETED`: Successfully finished with verified output artifacts.
* `FAILED`: Task raised exception or timed out.
* `SKIPPED`: Task bypassed due to upstream condition.

---

### 3. Concurrency, Storage & Isolation Model

#### 3.1. Filesystem Layout
To guarantee zero accidental file collisions across parallel workers, the storage layer is strictly partitioned. **Code and runtime data are separated.** The Git repository holds code, configuration, skills, templates and seed data only. All mutable runtime state lives under a configurable `DATA_ROOT`.

**Why:** Windows 11 commonly redirects `Documents` into OneDrive ("Known Folder Move"). OneDrive opening, locking and uploading `factory.db-wal`, `-shm` and multi-GB renders while the backend writes them causes `PermissionError` on rename, conflict copies, and corrupt cloud copies of a live database. It would also upload secrets.

```
<repo>\  (e.g. C:\Users\User\Documents\Projects\GTA6-Content-City\, may be OneDrive-synced)
├── src\  config\  skills\  renderers\remotion\  tests\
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
    │       ├── captions.json   # Whisper word-level timestamps (canonical caption format)
    │       ├── render_request.json  # Props file passed to Remotion (§3.3)
    │       ├── render_public\  # Hard links to the approved shared clips for this job only
    │       ├── raw_render.mp4  # Remotion output
    │       ├── master.mp4      # Final mastered video
    │       ├── preview.mp4     # 480p Telegram preview
    │       ├── logs\           # Per-task child-process stdout/stderr logs
    │       └── superseded\r{n}\  # Invalidated artifacts from earlier revisions (§2.2.3)
    └── published\              # Archive of published masters (checksummed, copied off-device)
```

**`DATA_ROOT` validation at startup** (stdlib only; the backend refuses to start on failure):
* The path is absolute, local (not UNC `\\server\...`, not a mapped network drive), ASCII-only, and ≤ 60 characters, so the deepest workspace path stays well under the legacy 260-character `MAX_PATH`.
* The path is not inside any of the `%OneDrive%`, `%OneDriveConsumer%` or `%OneDriveCommercial%` directories, and not inside the repository.
* The volume is NTFS (needed for hard links and reliable locking), checked with `ctypes` `GetVolumeInformationW`.
* At least `MIN_FREE_GB` (default 20) is free, checked with `shutil.disk_usage`.

Documents and tasks that refer to `storage/...` or `data/factory.db` mean the corresponding paths under `%DATA_ROOT%`.

#### 3.2. Worker Isolation & File Safety Rules
1. **Application-Level Scoped Workspaces:** A worker assigned to `job_id` is granted write permissions **strictly inside** `%DATA_ROOT%\storage\workspaces\{job_id}\`. (Hardened OS-level containerization is an optional future enhancement; child processes such as FFmpeg and Node are constrained by receiving only workspace-relative output paths and running with `cwd` set to the workspace.)
2. **Windows Path Validation:** Rejecting `../` alone is insufficient on Windows. Every path from configuration, a manifest, or model output passes one validator:
   - `job_id` must match `^job_\d{8}_\d{3,}$`. Asset file names must match `^[A-Za-z0-9_.-]{1,64}$` and contain no `:`, which blocks NTFS alternate data streams (`file.mp4:evil`) and drive-relative paths (`C:foo`).
   - Reject reserved device names (`CON`, `PRN`, `AUX`, `NUL`, `COM1`–`COM9`, `LPT1`–`LPT9`, with or without extension), names ending in a dot or space, and the prefixes `\\?\`, `\\.\` and `\\server\`.
   - Resolve, then contain: `p = (base / rel).resolve(strict=False)`; require `os.path.normcase(str(p)).startswith(os.path.normcase(str(base.resolve())) + os.sep)`. `Path.is_relative_to` is acceptable on resolved, normcased paths. This handles case-insensitivity and `..`.
   - Refuse to follow reparse points (symlinks and junctions) inside workspaces: `os.lstat(p).st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT` must be 0. (Python 3.11 has no `Path.is_junction()`; that arrives in 3.12.)
3. **Read-Only Shared Assets:** Media in `storage\shared\` can only be read. Defense in depth:
   - (a) Only the media intake command (`TSK-P2-MED-04`) writes there; workers have no code path that writes to it.
   - (b) Intake sets the read-only attribute on every file (`os.chmod(path, stat.S_IREAD)`, which maps to `FILE_ATTRIBUTE_READONLY` on Windows).
   - (c) Remotion receives clips through **hard links** (`os.link`, same NTFS volume) in the job's `render_public\` folder, created only for clips that pass the rights gate. Hard links share the file record, so the read-only attribute protects the original as well. Cleanup removes the link, never the shared file.
4. **Atomic Writes (Windows-safe staging):**
   - **Same directory, correct extension.** Write to `<stem>.tmp-<8 hex><suffix>` in the *same directory* as the target, e.g. `master.tmp-3f2a9c1d.mp4`. A temp file on another volume would make the rename non-atomic. FFmpeg and Remotion choose the container and codec from the extension, so `master.mp4.tmp` would fail with "Unable to find a suitable output format".
   - **Durability:** For Python-written files: `f.flush()` then `os.fsync(f.fileno())` before closing. For files written by a child process: after it exits, open the file `r+b` and `os.fsync` it. (Windows cannot `fsync` a directory; NTFS journaling covers the rename metadata.)
   - **Verify, then replace:** Check the checksum and/or `ffprobe` first, then call `os.replace(tmp, target)`. **Never `os.rename`**, which raises `FileExistsError` on Windows when the target exists.
   - **Locked-target retry:** If `os.replace` raises `PermissionError` (WinError 5, 32, or 33: target opened by Defender, the Search indexer, the Telegram uploader, or a media player), retry with backoff (50ms doubling, at most 8 attempts, about 6s total). If it still fails, leave the verified temp file in place, mark the task `FAILED` with `target_locked`, and let the normal retry policy handle it. A verified output is never deleted because of a lock.
   - **Text encoding:** All text and JSON files are written with `encoding="utf-8"` (JSON with `ensure_ascii=False`). Python 3.11 on Windows otherwise defaults to the ANSI code page (cp1252) and fails or garbles on curly quotes and emoji.
5. **Safe Cleanup & Archiving:**
   - Cleanup deletes only from an allowlist inside a validated workspace: `*.tmp-*`, `frames\`, `render_public\` (links), and `logs\` older than retention.
   - `script.json`, `voice.mp3`, `captions.json`, `master.mp4` and `preview.mp4` are deleted only by archival, and only after the published copy's checksum has been verified.
   - Cleanup never runs on a job in an active state or in `PENDING_REVIEW`/`PUBLISHING`.
   - On Windows, `shutil.rmtree` fails partway on read-only or open files. Use an `onerror` handler that clears the read-only attribute **only for paths inside the workspace** and retries once. Remaining failures are logged and retried by the next maintenance pass, and the job is not marked archived until the directory is gone.
6. **OS-Level File Locking:** Where shared state must be updated (knowledge base import, intake), workers acquire an exclusive `filelock.FileLock` with a 5-second timeout. In-process mutual exclusion (the render slot, the DB writer) uses `asyncio` primitives, not file locks.
7. **Antivirus Interaction:** Windows Defender real-time scanning can briefly lock new media files; this is handled by the retry in rule 4. Adding Defender exclusions is a **user decision** with a security trade-off. If the operator chooses to, exclude only `%DATA_ROOT%\db\` (recommended by SQLite performance practice), never `storage\shared\` or intake folders that receive third-party media.

#### 3.3. Child Process Execution Model (Windows 11)
All external tools (Node/Remotion and its Chromium, FFmpeg/FFprobe, the Whisper worker, Piper) run through **one** subprocess helper. This fixes how processes start, how output is captured, how timeouts work, and how processes are killed.

1. **No shell and no `.cmd` shims.** Always use `subprocess.Popen([absolute_exe, *args], shell=False)`. Executables are resolved once at startup with `shutil.which` or configuration, and the absolute paths are logged. `npx`, `npm` and other `.cmd`/`.bat` shims are never executed, because Windows runs them through `cmd.exe`, whose quoting rules differ from `CreateProcess` and allow argument injection or mangling of user-derived text.
2. **Arguments carry paths, never content.** Topic text, script text and props are written to UTF-8 JSON files in the workspace, and only the file path is passed. This also avoids the 32,767-character command-line limit.
3. **Output handling (no pipe deadlocks).** `stdin=subprocess.DEVNULL`. `stdout` and `stderr` are redirected to files in `workspaces\{job_id}\logs\{task}.log`; pipes that nobody reads are never used. Log files are decoded with `encoding="utf-8", errors="replace"`.
4. **Process-tree containment (Job Objects).** At startup the backend creates a Windows **Job Object** with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` and assigns *itself* to it, using stdlib `ctypes` calls (`CreateJobObjectW`, `SetInformationJobObject`, `AssignProcessToJobObject`). Every descendant (node → chrome-headless-shell → GPU and renderer helpers, ffmpeg, the Whisper worker) inherits membership automatically. If the backend exits **for any reason**, including a crash, `TerminateProcess` or console close, Windows kills the entire tree, so no orphan Chromium can hold RAM or lock workspace files. Nested jobs are supported on Windows 8 and later, so this works when the backend is itself started inside an IDE or terminal job.
5. **Per-task kill (watchdog, timeout, cancellation).** The helper records `child_pid` and `child_started_at` in `tasks`. To stop one task, it runs `taskkill /PID <pid> /T /F` (`/T` walks the tree) and then `proc.wait(10)`. `proc.kill()` alone terminates only the direct child and leaves its grandchildren running. The helper wraps the wait in `try/finally` so that `asyncio.CancelledError` (shutdown) or a timeout always kills the tree; cancelling the awaiting coroutine never leaves the process running.
6. **Event-loop independence.** The helper uses `Popen` plus `await asyncio.to_thread(proc.wait, timeout)`, so it works under both the Proactor and Selector loops (§2.1).
7. **Never kill by image name.** `taskkill /IM python.exe` (or `node.exe`) kills unrelated processes on the host, such as IDE language servers, other virtual environments and other Node apps. Operators stop the backend with the PID from `%DATA_ROOT%\run\backend.pid`; the Job Object then removes all descendants.
8. **Heavy-media slot.** One `asyncio.Semaphore(1)` (the "heavy slot") serializes the memory-intensive stages: the Remotion render, Whisper transcription, and FFmpeg mastering. Lightweight calls (ffprobe, LLM, TTS HTTP) do not take it. This bounds peak RAM to a single heavy stage, which is adequate for the 2–10 videos/day target. Trade-off: VOICING of job B waits for RENDERING of job A.
9. **Per-stage timeouts** (configurable): Whisper 180s, Remotion render 600s, FFmpeg master 300s, ffprobe 30s, Piper 120s. First-run downloads (Chrome Headless Shell, Whisper and Piper models) happen in a one-time provisioning command, not inside timed tasks.

**Tool-specific rules:**
* **FFmpeg / FFprobe:**
  - Always pass `-hide_banner -nostdin -y -loglevel error`. Without `-y` and `-nostdin`, an existing output file triggers an interactive `Overwrite? [y/N]` prompt that hangs until the watchdog fires.
  - Output always goes to a staged `*.tmp-*.mp4` (§3.2 rule 4), and `-progress <file>` can be used for progress events.
  - Inputs (voice, music, each SFX) are passed with `-i` and referenced by stream index in `-filter_complex`. Windows paths are never embedded inside filtergraph strings, because `:` and `\` are filtergraph metacharacters. If a filter must take a file name, run with `cwd` set to the workspace and pass a relative name with forward slashes.
* **Whisper (`faster-whisper`):**
  - Runs in a **separate Python child process** (`python -X utf8 -I -m src.media.whisper_worker --audio voice.mp3 --out captions.tmp-xxxx.json`) through the same helper. It does not run inside the backend process. Reasons: CTranslate2 inference blocks for seconds, and a native crash such as a missing CUDA/cuDNN DLL, which is common on Windows, would otherwise kill the FastAPI backend and the review gateway with it.
  - Models load from `%DATA_ROOT%\models` (`download_root`), with `HF_HUB_OFFLINE=1` after provisioning and `HF_HUB_DISABLE_SYMLINKS_WARNING=1`.
  - The default device is `cpu` with `compute_type=int8`; CUDA is opt-in after a provisioning smoke test.
* **Remotion:** See §4 (bounded concurrency, Node entry script, props file).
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

### 4. Video Rendering Engine: Remotion vs HyperFrames

A critical architectural decision in the media pipeline is the selection of the video rendering engine. The two primary candidates have been comprehensively evaluated:

| Architectural Metric | Remotion | HyperFrames |
|---|---|---|
| **Underlying Technology** | React 18, TypeScript, Node.js, Chromium/Puppeteer | Modern Web Canvas / Rust / Headless Compositor |
| **Rendering Mechanism** | Headless Chrome frames exported via Puppeteer to FFmpeg | Native canvas/WASM rendering piped directly to FFmpeg |
| **System Resource Footprint** | **High** (~1.2GB–2.0GB RAM per headless Chromium instance at low concurrency. Remotion opens one browser tab per `concurrency` unit and **defaults to half the CPU cores**, so RAM scales with core count unless clamped. Decoding 4K sources raises it further; TBD, see ASM-01) | **Moderate to Low** (~300MB–600MB RAM) |
| **Render Speed (1080x1920 Short)** | ~1.2x to 1.8x real-time (45s video renders in ~55–80s) | ~2.5x to 4.0x real-time (45s video renders in ~20–35s) |
| **Ecosystem & Component Maturity** | **Extremely High** (Massive library, Tailwind, typography tools, community packages) | **Emerging** (Smaller community, fewer pre-built UI components) |
| **Templating Flexibility** | Full React component ecosystem, JSX, SVG animations, CSS modules | Code-driven JSON/JS canvas templates |
| **Licensing** | Public Pricing: **Free License** for eligible individuals and small entities of up to 3 people (including automation). "Remotion for Automators" applies to Company License users (>3 people) with a $100/mo minimum. | MIT / Open Source or specific vendor license |
| **Deterministic Frame Rendering** | 100% deterministic (frame-by-frame clock control) | Highly deterministic |
| **Installation & Maintenance** | Requires Node.js LTS, Chromium binary, npm packages | Lightweight binary or Node runner |

#### Decision & Recommendation for MVP:
1. **MVP Engine Selection:** **Remotion**.
   - *Rationale:* In Phase 0–3, rapid iteration of subtitle animations, visual effects, progress bars, sound effect syncing, and text callouts is paramount. Remotion's mature React-based ecosystem allows instantaneous template creation, robust subtitle formatting (`@remotion/captions`), and visual previewing via the Remotion Studio web UI (`npx remotion preview`).
   - *Studio note:* `npx remotion preview`/`studio` is a **developer-time** command typed by a human in a terminal. The backend never calls `npx` (§3.3).
2. **Performance Mitigation (bounded at two levels):**
   - **Jobs:** At most $N=1$ simultaneous render, enforced by the heavy-media slot (§3.3 rule 8), which also excludes concurrent Whisper and FFmpeg mastering.
   - **Inside one render:** Remotion's frame `concurrency` is set **explicitly** to `REMOTION_CONCURRENCY` (default 2, allowed range 1–4) and never left at its CPU-based default. The Phase 3 benchmark (ASM-01) picks the final value by measuring peak working set.
   - **Source media:** 4K sources are pre-transcoded at intake into 1080x1920-compatible proxies, and templates use `<OffthreadVideo>` so that frames are extracted by Remotion's FFmpeg-based compositor instead of decoded inside Chromium.
   - **Memory guard:** A watchdog samples available physical memory every 2s via `ctypes` `GlobalMemoryStatusEx` (stdlib only; `psutil` is not required). If available memory falls below 15% for 10s, it kills the render tree (§3.3 rule 5) and fails the task with `memory_pressure`. The retry then uses `concurrency=1`. Note that Node's `--max-old-space-size` limits only the Node heap, not Chromium's renderer processes, so it is not a memory guard.
3. **Windows Invocation Contract:** The backend runs `"<abs path>\node.exe" renderers\remotion\render.mjs "<workspace>\render_request.json"`. `render.mjs` is a small project-owned entry script that calls `@remotion/renderer` (`selectComposition` / `renderMedia`) with the props, `concurrency`, `publicDir = <workspace>\render_public`, and an output path of `raw_render.tmp-xxxx.mp4`. It writes a result JSON and exits non-zero on failure.
   - **Why not `npx remotion render`:** `npx` is `npx.cmd` on Windows. It cannot be launched without a shell, and through `cmd.exe` it re-parses arguments.
   - **Why a props file:** Inline `--props='{...}'` JSON breaks under Windows quoting rules.
   - **Fallback:** If the entry script is not yet available, invoke the CLI's JavaScript entry directly with `node.exe` (its path is resolved from `node_modules/@remotion/cli/package.json` → `bin`) and pass `--props=<path to render_request.json> --concurrency=<n>`.
   - **Provisioning:** Chrome Headless Shell is downloaded during provisioning (`TSK-P3-VID-04.1`), not during the first timed render.
4. **Licensing Eligibility Check:** Remotion's public terms allow eligible individuals and small organizations of up to 3 people to use the Free License, including automated video generation. "Remotion for Automators" is a feature tier for Company License holders with a $100/month minimum. Our small project does not assume a $100/month fee automatically; an eligibility check will be conducted prior to production deployment to confirm team size ($\le 3$) and non-competing terms.
5. **Future Migration Path (Phase 4+):** If monthly volume scales beyond 10 videos/day, entity size exceeds 3 people, or server compute costs become a bottleneck, the rendering layer is abstracted behind a standard interface (`IVideoRenderer`), enabling a zero-downtime swap to HyperFrames.

---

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
    participant REN as Remotion Engine
    participant FF as FFmpeg
    participant TG as Telegram Bot
    participant YT as YouTube Data API

    CHQ->>RC: Trigger Trend Ingestion
    RC->>RC: Deduplicate & Score Topics
    RC-->>CHQ: Qualified Topic Pitch (topic_id)
    CHQ->>MR: Generate Script (Skill: v1/shorts_script)
    MR-->>CHQ: Structured JSON Script (Scenes, Voiceover Text)
    CHQ->>TTS: Synthesize Audio (voice.mp3)
    TTS-->>CHQ: voice.mp3 stored in sandbox
    CHQ->>WH: Transcribe & Align Words (voice.mp3)
    WH-->>CHQ: Word-level Timings (captions.json)
    CHQ->>REN: Render Dynamic Composition (Template + Captions + B-Roll)
    REN-->>CHQ: Rendered Frames / Raw Video (raw_render.mp4)
    CHQ->>FF: Final Audio Mix, Compression, Normalization (master.mp4)
    FF-->>CHQ: Verified master.mp4
    CHQ->>TG: Send Video Preview & Approval Buttons
    TG-->>CHQ: Admin clicks [APPROVE] + Selects Privacy (Default: Unlisted)
    CHQ->>CHQ: Conditional Transition APPROVED -> PUBLISHING (+ publish_marker)
    CHQ->>YT: Open resumable session (videos.insert bucket); persist session URI
    CHQ->>YT: Upload chunks (resume on failure; never re-insert)
    YT-->>CHQ: Video ID & Published URL
    CHQ->>CHQ: Transition State: PUBLISHED
    Note over CHQ,YT: On crash/ambiguity: query session -> search uploads for marker -> else PUBLISH_VERIFICATION_REQUIRED (human)
```

---

### 6. Event Persistence & Streaming Architecture for Babylon.js (Phase 5)

#### 6.1. Phase 1 Persistent Event Outbox
From Phase 1 onward, every backend state transition writes an immutable `AgentCityEvent` directly to the SQLite `event_outbox` table. This decouples business logic from external transports and guarantees an audit trail.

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
  - `[ Approve & Publish ]` -> Prompts for explicit privacy status (`[ Unlisted (Default) ]`, `[ Public ]`, `[ Private ]`) -> Transitions Job state from `PENDING_REVIEW` to `APPROVED` -> `PUBLISHING`.
  - `[ Request Script Revision ]` -> Prompts admin for feedback notes -> Transitions Job state from `PENDING_REVIEW` to `REVISION_REQUESTED` (requeues at `SCRIPTING`).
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
