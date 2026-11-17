# Architecture Decision Records (ADR Master Log)
## GTA VI Content Factory & AI Agent City

---

### 1. ADR Governance & Status Index

This document formalizes every major architectural, technical, and operational decision made for the GTA VI Content Factory.

| ADR ID | Decision Title | Status | Impact Area |
|---|---|---|---|
| **ADR-001** | Core Backend Framework: Python 3.11+ & FastAPI | **APPROVED** | Central Backend |
| **ADR-002** | Primary Database: SQLite in WAL Mode for MVP | **APPROVED** | Persistence Layer |
| **ADR-003** | FFmpeg as the sole MVP renderer | **REVISED** | Media Pipeline |
| **ADR-004** | Single configured production AI provider/model behind AIModelRouter | **REVISED** | AI Strategy |
| **ADR-005** | Human Review Gateway: Telegram Bot API over Custom Web UI | **APPROVED** | Operations & Review |
| **ADR-006** | Visualization Timing: Defer Babylon.js 3D City to Phase 5 | **APPROVED** | Frontend & UI |
| **ADR-007** | Task Queue Architecture: Asyncio TaskGroup + SQLite FSM | **APPROVED** | Worker Concurrency |
| **ADR-008** | One verified TTS and one benchmarked STT path for MVP | **REVISED** | Audio Pipeline |
| **ADR-009** | Make.com Role: Auxiliary Webhook Sink, Never Main Orchestrator | **APPROVED** | Integration Boundary |
| **ADR-010** | Windows 11 Host Runtime: DATA_ROOT, Single Instance, Process-Tree Containment | **APPROVED** | Host Reliability |
| **ADR-011** | Publishing Idempotency: Resumable Uploads, Markers & Human Verification | **APPROVED** | Distribution |
| **ADR-012** | Checkpoint Integrity: Input-Hashed Artifacts & Revision Invalidation | **APPROVED** | Recovery |
| **ADR-013** | Dual First-Class Formats, ResearchPackage Reuse & QC-Gated Review | **APPROVED** | Product and Media Pipeline |

> **Audit amendment (Windows Reliability Audit, Phase 0):** ADR-002, ADR-003, ADR-005, ADR-007 and ADR-008 carry reliability amendments; ADR-010 to ADR-012 capture host/recovery/publish decisions. ADR-013 records the dual-format, reusable research and QC baseline. Implementation details live in [ARCHITECTURE.md](ARCHITECTURE.md) §2.1–§3.4, §4 and §7.

---

### 2. Architectural Decision Records

---

#### ADR-001: Core Backend Framework — Python 3.11+ and FastAPI

* **Status:** **APPROVED**
* **Context:** The system requires an asynchronous, highly maintainable central backend capable of coordinating scrapers, executing AI Model Router queries, running mathematical heuristics, invoking CLI tools (FFmpeg, Whisper), and serving SSE event streams (Phase 5 only).
* **Considered Alternatives:**
  1. *Node.js (NestJS / Express):* Strong async I/O, but would add a second backend language/runtime where the MVP's data, media tools and deterministic services already use Python.
  2. *Go (Golang):* Exceptional performance and minimal memory footprint, but slower development iteration speed for rapid prompt tuning and lacks native Whisper/PyTorch ecosystems.
  3. *Python 3.11+ & FastAPI:* Native ecosystem for Whisper (`faster-whisper`), PyTorch, BeautifulSoup, and Pydantic v2; high async throughput; outstanding developer velocity.
* **Decision:** Adopt **Python 3.11+ with FastAPI and Uvicorn**.
* **Consequences:**
  - *Positive:* Direct integration with Python AI/ML libraries; single-language backend for scraping, data modeling, and orchestration; Pydantic v2 provides blazingly fast deterministic data validation.
  - *Negative:* Python CPU-bound tasks can block the event loop if not offloaded to `run_in_executor` or background subprocesses.
  - *Mitigation:* Heavy media processing (FFmpeg and selected STT inference) is executed in non-blocking worker subprocesses.

---

#### ADR-002: Primary Database — SQLite in WAL Mode for MVP

* **Status:** **APPROVED**
* **Context:** The factory needs a reliable, atomic transactional store for jobs, tasks, topics, claims, and the financial cost ledger. Running managed PostgreSQL and Redis instances incurs continuous cloud hosting costs ($15–$40/month) even when idle.
* **Considered Alternatives:**
  1. *PostgreSQL + Redis (Celery):* Production standard, massive concurrency, but adds infrastructure complexity, docker configurations, and recurring monthly hosting bills.
  2. *MongoDB / Document DB:* Flexible schema, but lacks strict ACID foreign keys, making financial ledger auditing prone to drift.
  3. *SQLite 3 in WAL Mode:* Zero-cost, zero-configuration, single-file embedded database supporting concurrent reads and serialized atomic writes with microsecond query latency.
* **Decision:** Adopt **SQLite 3 configured with Write-Ahead Logging (WAL) and foreign keys enabled** for Phases 0 through 4, with strict single-host execution and serialized write transactions.
* **Consequences:**
  - *Positive:* $0.00 infrastructure cost; zero maintenance; atomic durability; simple local backup via the stdlib `sqlite3` online backup API (a plain copy of the `.db` file is **not** a valid backup under WAL; see Reliability Amendment).
  - *Negative:* Write concurrency is serialized (**strictly one writer at a time**); WAL relies on shared memory (`.shm`) and local OS file locks, meaning **all participating processes must reside on the same physical host** (cannot be shared over network filesystems like NFS or SMB).
  - *Mitigation & Durable Recovery:* Configure `PRAGMA busy_timeout = 10000` and keep write transactions ultra-short (<5ms). On application restart, an automated recovery sweep queries SQLite for unfinished in-flight jobs (`RESEARCHING`, `SCRIPTING`, `VOICING`, `RENDERING`), transitions them to `RECOVERING`, and requeues them from their last valid disk checkpoint. Use SQLAlchemy 2.0 ORM to preserve a frictionless migration path to PostgreSQL if Phase 5 requires distributed multi-host clustering.
  - *Reliability Amendment (Windows Audit):*
    1. **`BEGIN IMMEDIATE`** for every write transaction. Deferred transactions that upgrade from read to write fail with `SQLITE_BUSY` immediately, ignoring `busy_timeout`.
    2. **One serialized writer connection** behind an `asyncio.Lock`.
    3. **Compare-and-set FSM transitions** (`WHERE current_state = :from AND state_version = :v`, proceed only if `rowcount == 1`).
    4. **`synchronous = FULL`**. *Trade-off:* one extra fsync per commit, negligible at tens of writes per job, in exchange for committed state transitions surviving power loss. `NORMAL` could silently roll a `PUBLISHED` job back to `PUBLISHING`. The decision is revisited only if a Phase 1 benchmark shows measurable cost.
    5. **Location:** the database lives at `%DATA_ROOT%\db\` outside OneDrive-synced folders (ADR-010).
    6. **Backups** use `Connection.backup()`, then `PRAGMA integrity_check` and `foreign_key_check`, then atomic rename. Rotation is 7 daily / 4 weekly / 6 monthly, plus an off-device copy.
    7. **Recovery** is bounded by `recovery_attempts` (ADR-007).

    *Alembic note:* SQLite migrations require `render_as_batch=True`, and every migration except the initial `0001` migration on a new, empty database is preceded by a verified backup. Startup never upgrades the schema; it refuses to start unless the database is at the Alembic head revision (ARCHITECTURE §2.2). `alembic check` detects model/migration drift; it is **not** an integrity check.

---

#### ADR-003: FFmpeg-only MVP Rendering

* **Status:** **REVISED — MVP baseline**
* **Decision:** Use FFmpeg with simple reusable templates as the sole MVP rendering path. FFmpeg handles cutting/concatenation, scaling/cropping, audio mixing, subtitles, overlays, transitions, encoding and MP4 output. Benchmark on the Windows 11 host before setting throughput or memory targets.
* **Compliance:** Verify the exact FFmpeg build configuration and linked components. FFmpeg's base license is LGPL; enabling optional GPL components changes the applicable obligations. Record binary provenance and configuration.
* **Consequences:** No additional renderer or browser runtime is part of the MVP. Reopen only through a later decision backed by a demonstrated unmet requirement.

#### ADR-004: Production AI Provider Boundary

* **Status:** **REVISED — MVP baseline**
* **Decision:** Development assistants (Codex, Claude Code, Gemini, Antigravity if available) are independent authoring/review tools; their subscriptions are not production API access. Production uses one configured provider and one selected model behind `AIModelRouter`. Provider/model IDs and verified prices live in configuration. No mandatory runtime fallback, multi-tier routing, cascade, or framework in MVP. A provider adapter keeps replacement possible without rewriting business logic.
* **Consequences:** Unknown model, price, terms, or availability blocks paid calls. Future multi-provider fallback requires a later ADR and compatibility/cost tests. Poe offers an official external OpenAI-compatible API, uses points, and has documented limitations; this is a candidate only, not a selected provider or assumed price.

#### ADR-005: Human Review Gateway — Telegram Bot API over Custom Web UI

* **Status:** **APPROVED**
* **Context:** The MVP requires human verification before publishing (reviewing script, video clip, tags, and cost). Building, securing, and maintaining a custom web frontend with authentication, video streaming, and mobile responsiveness would delay MVP launch by weeks.
* **Considered Alternatives:**
  1. *Custom Next.js / React Admin Web Dashboard:* Fully customizable, but requires frontend hosting, mobile optimization, authentication security, and continuous maintenance.
  2. *Email Notifications with Webhook Links:* Asynchronous, but slow mobile review experience and lacks instant interactive action buttons.
  3. *Telegram Bot API:* available within documented platform limits and terms; interactive inline keyboard buttons (`Approve`, `Revise`, `Reject`).
* **Decision:** Adopt **Telegram Bot API** as the primary human-in-the-loop terminal for MVP, enforcing canonical state machine transitions.
* **Consequences:**
  - *Positive:* Avoids a custom frontend; requires authorized-user checks on every update and verification of current media delivery limits/terms.
  - *Canonical State Integration:* `[ Approve ]` prompts the admin for an explicit privacy choice (`unlisted` default, `public`, `private`), transitioning from `PENDING_REVIEW` to `APPROVED`; Publisher later enters `PUBLISHING`. `[ Request Revision ]` records a targeted revision type and transitions to `REVISION_REQUESTED`. `[ Reject & Archive ]` transitions to `REJECTED`.
  - *Negative:* Telegram limits bot video uploads to 50MB per file; review cards must fit within Telegram message formatting limits.
  - *Mitigation:* Backend compresses preview video clips to <15MB (480p) for Telegram dispatch while storing full-resolution 1080p master files locally.
  - *Reliability Amendment (Windows Audit):*
    - **Duplicate delivery:** Telegram can deliver the same callback more than once (double tap, or re-delivery after a bot restart).
    - **Approval flow:** `[ Approve & Publish ]` changes no state. The privacy click performs one compare-and-set transition `PENDING_REVIEW → APPROVED` keyed on `state_version` carried in `callback_data`. Duplicate or stale callbacks get `rowcount == 0` and are answered "already processed" with no side effects.
    - **Publishing trigger:** Publishing is started only by a supervisor observing the committed `APPROVED` state.
    - **Authorization:** Every update, including callback queries, is checked against `ADMIN_TELEGRAM_USER_ID`.

---

#### ADR-006: Visualization Timing — Defer Babylon.js 3D City to Phase 5

* **Status:** **APPROVED**
* **Context:** The project vision includes a real-time visual 3D city in Babylon.js where buildings represent departments and characters reflect backend events. Building the 3D visualization simultaneously with the content pipeline risks dividing resources and delaying revenue generation.
* **Considered Alternatives:**
  1. *Build 3D Frontend in Parallel with Backend (Phase 1):* High visual appeal early, but risks building animations for backend architectures that are still mutating.
  2. *Use Pre-Made 2D Dashboard (Grafana / Retool):* Practical, but does not fulfill the project vision of an engaging agent city.
  3. *Strict Phased Decoupling:* Build and stabilize the automated content engine first (Phases 0–4), log all lifecycle events into an SQLite Event Outbox table from Phase 1, and construct the Babylon.js 3D city connected via Server-Sent Events (SSE) strictly in Phase 5.
* **Decision:** **Strictly defer Babylon.js 3D City implementation to Phase 5.**
* **Consequences:**
  - *Positive:* 100% of engineering bandwidth focuses on content quality, pipeline stability, unit economics, and audience growth; backend architecture stabilizes before 3D assets are modeled.
  - *Negative:* No visual 3D city during initial MVP testing.
  - *Mitigation:* The backend implements the persistent `event_outbox` table in SQLite during Phase 1. In Phase 5, a lightweight Server-Sent Events (SSE) endpoint (`/api/v1/events/stream`) is added to stream these persisted events to Babylon.js. SSE is chosen over WebSocket because the 3D visual city is a purely unidirectional consumer (Backend -> City View Layer).

---

#### ADR-007: Task Queue Architecture — Asyncio TaskGroup + SQLite FSM

* **Status:** **APPROVED**
* **Context:** Parallel tasks (scraping, scripting, rendering, uploading) require background execution, state tracking, and retry management without incurring dedicated message broker overhead.
* **Considered Alternatives:**
  1. *Celery + RabbitMQ / Redis:* Robust distributed task queue, but requires multiple persistent daemon processes, high memory footprint, and separate deployment management.
  2. *Temporal / Airflow:* Heavy enterprise workflow engines; massive overkill for an MVP with two quality videos per day as an empirical benchmark, not a guarantee.
  3. *Python 3.11 `asyncio.TaskGroup` + SQLite Persistent State Machine:* Built directly into the FastAPI backend; tasks pull jobs from the SQLite `jobs` table; state transitions are ACID-backed.
* **Decision:** Implement **SQLite-backed Finite State Machine (FSM) driven by Python `asyncio` task pools**, clearly separating runtime concurrency from durable persistence.
* **Consequences:**
  - *Positive:* Zero additional daemon processes; runs entirely within a single Python process; persistent state survives application restarts.
  - *Runtime Lifecycle vs. Durable Persistence:* `asyncio.TaskGroup` is strictly an in-memory manager for coroutine concurrency, task cancellation, and exception bubbling during live execution. It does **not** provide durable persistence. Durable job tracking is exclusively maintained in the SQLite `jobs` and `tasks` tables.
  - *Durable Restart Recovery:* If the application crashes or restarts, the in-flight `TaskGroup` coroutines die cleanly. On reboot, a startup reconciliation sweep queries SQLite for unfinished jobs and resumes them from their last durable disk checkpoint.
  - *Negative:* Not distributed across multiple physical machines without refactoring.
  - *Mitigation:* The system is partitioned so that worker interfaces can easily plug into Celery or Redis queues in the future if workload exceeds single-machine capacity.
  - *Reliability Amendment (Windows Audit):*
    1. **Exception isolation:** `TaskGroup` cancels all siblings when one child raises. It therefore hosts only long-lived supervisors. Each job runs inside a `try/except Exception` boundary that marks the task `FAILED`, and supervisors restart with backoff.
    2. **Bounded recovery:** The startup sweep increments `jobs.recovery_attempts` in the same transaction that moves a job to `RECOVERING`, *before* resuming work. The mandatory, explicitly configured `MAX_RECOVERY_ATTEMPTS` has no default; when the limit is exceeded, the job goes to `FAILED` and is never requeued automatically. This stops poison jobs, such as one that OOMs the host, from crash-looping on every restart.
    3. **Interrupted publishing:** `PUBLISHING` is never auto-retried (ADR-011).
    4. **Cancellation:** Cancellation always kills child process trees (ADR-010).

---

#### ADR-008: One TTS and One STT Path in MVP

* **Status:** **REVISED — selection gated**
* **Decision:** Select exactly one documented TTS path after verifying terms, price, Windows operation and a measurable voice-quality check; select exactly one STT path after comparison and measurement. No several-engine fallback is maintained.
* **Piper:** Active OHF-Voice engine is GPL-3.0-or-later; each voice has separate license and model-card/training-lineage conditions. Use only after GPL obligations and the selected voice's commercial-use permission are confirmed.
* **EdgeTTS:** Wrapper license does not grant rights to Microsoft's consumer Edge Read Aloud endpoint. Commercial rights and service reliability remain unconfirmed; excluded from default MVP.
* **Fallback selection:** If Piper or another local voice is unsuitable or legally unconfirmed, choose one documented commercial TTS provider and verify current price and terms before use. TTS provider remains TBD.
* **STT:** Compare local faster-whisper with Groq-hosted Whisper. Use faster-whisper only after Windows CPU/GPU/RAM, accuracy, word-timestamp and speed benchmark. Otherwise select the hosted path only after current price, privacy, retention and reliability review. No caption scraping; transcribe only permitted material. STT provider remains TBD.
* **Acceptance evidence:** Blind human voice-quality rubric and minimum score are set before comparison, with at least three representative scripts; record intelligibility, pronunciation errors, pacing, artifacting and listener preference. Score threshold remains TBD until reviewers approve it.

#### ADR-009: Make.com Role — Auxiliary Webhook Sink, Never Main Orchestrator

* **Status:** **APPROVED**
* **Context:** No-code platforms like Make.com (formerly Integromat) are tempting for quick integrations, but using them for core logic introduces vendor lock-in, recurring operational subscription costs, opaque error handling, and file size transfer limitations.
* **Considered Alternatives:**
  1. *Make.com as Core Orchestrator:* Easy visual builder, but cannot handle large video binaries, crashes on long renders, and charges per operation ($10–$30/mo).
  2. *Zero Make.com Integration:* Pure code everywhere, which is clean but requires writing custom code for minor third-party notifications.
  3. *Make.com as Auxiliary Webhook Consumer Only:* Core pipeline is 100% Python/FastAPI. When a video is published, a single lightweight JSON webhook can optionally notify Make to update a Google Sheet, Discord channel, or Notion board.
* **Decision:** **Restrict Make.com strictly to auxiliary outbound notifications; prohibit Make from the core orchestration and media path.**
* **Consequences:**
  - *Positive:* Zero dependencies on third-party no-code runtimes for core production; zero chance of pipeline stoppage from Make operation quota exhaustion.
  - *Negative:* Social syndication to non-standard platforms requires custom Python connectors if Make is not utilized.
  - *Mitigation:* Implement the YouTube connector only after access and quota verification; other-platform publishing is deferred.

---

#### ADR-010: Windows 11 Host Runtime — DATA_ROOT, Single Instance, Process-Tree Containment

* **Status:** **APPROVED**
* **Context:** The MVP runs on a Windows 11 workstation. Several Unix-centric assumptions in Phase 0 fail there:
  - there is no `SIGKILL`, and child processes do not die with their parent;
  - `npx` is a `.cmd` shim;
  - `os.rename` refuses to overwrite;
  - `Documents` is commonly synchronized by OneDrive;
  - Python 3.11 defaults to the ANSI code page for text I/O;
  - `taskkill /IM python.exe` kills unrelated processes.
* **Considered Alternatives:**
  1. *WSL2 / Docker Desktop:* Restores POSIX semantics but adds a VM, a second file system boundary (slow `/mnt/c` I/O for multi-GB media), GPU passthrough complexity, and more moving parts for a solo operator.
  2. *Native Windows with ad-hoc fixes per tool:* Minimal effort now, but inconsistent behavior that is easy to regress.
  3. *Native Windows with one explicit host-runtime contract:* A small set of stdlib-based rules applied uniformly.
* **Decision:** Adopt **native Windows 11 with an explicit host-runtime contract** ([ARCHITECTURE.md](ARCHITECTURE.md) §2.1, §3.1–§3.4):
  1. All mutable runtime state lives under a validated, configurable `DATA_ROOT` (default `C:\GTA6CF\`): local NTFS path outside OneDrive and the repository. Do not impose non-ASCII or fixed length restrictions without a demonstrated tool/Windows constraint.
  2. A single-instance lock on `%DATA_ROOT%\run\backend.lock`, plus a PID file. Windows uses a stable non-truncating `msvcrt.locking` file; POSIX uses `filelock`. The Windows lock file is never unlinked on release. Exactly one Uvicorn worker, and no `--reload` in production.
  3. Each child gets a private Job Object with `KILL_ON_JOB_CLOSE` (`ctypes`). Windows creates it suspended with documented `PROC_THREAD_ATTRIBUTE_JOB_LIST` membership, then resumes it; job membership is atomic with process creation, closing the backend-death gap during launch. Descendants inherit the job; per-task timeout, cancellation, normal-exit cleanup and backend termination close only that task's job. Processes are never killed by image name.
  4. One subprocess helper: absolute executables, no shell or `.cmd` shims, arguments carry file paths only, stdout/stderr go to log files, `stdin=DEVNULL`, and it is event-loop independent. Windows uses documented `CreateProcessW`/`ResumeThread` APIs; POSIX uses `Popen` plus `asyncio.to_thread` waits.
  5. Staged writes use `<stem>.tmp-<hex><ext>` in the same directory, then fsync, verify, and `os.replace` with a bounded `PermissionError` retry.
  6. UTF-8 everywhere (`-X utf8`, explicit `encoding="utf-8"`).
  7. Secrets live in `%DATA_ROOT%\secrets\`, use `SecretStr`, are redacted from logs, and are not inherited by child processes.
* **Consequences:**
  - *Positive:* Uses the standard library (`ctypes`, `msvcrt`, `subprocess`, `os`, `stat`, `shutil`, `sqlite3`) plus the already-planned `filelock` for POSIX locking. Crash-safe cleanup of FFmpeg/STT process trees. No OneDrive interference with live data.
  - *Negative:* Windows-specific `ctypes` code (suspended process creation, Job Objects, `GlobalMemoryStatusEx`, `SetThreadExecutionState`, volume check) needs its own smoke tests. POSIX portability needs a small platform shim.
  - *Trade-off accepted:* The Job Object kills children when the backend exits, which means a deliberate restart also aborts an in-flight render. This is intended: recovery resumes from the last valid checkpoint (ADR-012).

---

#### ADR-011: Publishing Idempotency — Resumable Uploads, Markers & Human Verification

* **Status:** **APPROVED**
* **Context:** `videos.insert` is not idempotent. Retrying after a crash or an ambiguous network failure can create a duplicate public video and consumes the separate upload-call bucket (check its current limit before publishing). Job state alone cannot tell whether YouTube received the file.
* **Considered Alternatives:**
  1. *Blind retry on failure:* Simple, but creates duplicate public videos. Rejected.
  2. *Never retry; always ask the human:* Safe, but noisy for routine transient failures.
  3. *Persisted resumable session + marker-based detection + human escalation on uncertainty.*
* **Decision:** Adopt alternative 3 ([ARCHITECTURE.md](ARCHITECTURE.md) §2.2.2):
  1. Generate a `publish_marker` in the `APPROVED → PUBLISHING` transition and embed it in the description and a tag.
  2. Use resumable uploads only, and persist the session URI before sending bytes.
  3. On ambiguity, query the session status and resume. If the session is gone, look up the marker in the uploads playlist (1 unit, default pool).
  4. If there is no single confirmed match, go to the new state `PUBLISH_VERIFICATION_REQUIRED` and ask the human. Record `PUBLISHED` only after remote video status/URL and thumbnail application are verified; thumbnail retries never reinsert the video.
  5. A fresh `videos.insert` happens only after a human click, and always with a new marker.
* **Consequences:**
  - *Positive:* No automatic duplicate uploads. Transient failures still self-heal by resuming.
  - *Negative:* Adds one canonical job state and four `jobs` columns. A small number of uncertain cases need a human tap.
  - *Trade-off:* A video that uploaded successfully but is not yet listed (listing delay) is escalated instead of auto-confirmed. We accept the occasional extra tap in exchange for zero duplicate publishes.

---

#### ADR-012: Checkpoint Integrity — Input-Hashed Artifacts & Revision Invalidation

* **Status:** **APPROVED**
* **Context:** Phase 0 resumed jobs whenever a checkpoint file "exists and is intact". After a script revision, old voice, alignment, ASS caption and render artifacts could otherwise be paired with new content.
* **Decision** ([ARCHITECTURE.md](ARCHITECTURE.md) §2.2.3):
  - **Validity rule:** A checkpoint is valid only if its `assets` row has `is_valid = 1` for the current `revision`, the file's SHA-256 and size match, its `input_sha256` matches the freshly computed hash of its upstream inputs, and (for media) it passes `ffprobe`.
  - **Revisions:** A revision increments `jobs.revision` and invalidates every downstream asset in the same transaction. The files are moved to `superseded\r{n}\` instead of being deleted.
* **Consequences:**
  - *Positive:* Correct audio/video pairing after revisions and crashes. No regeneration of valid work, preserving the cost-saving goal in [COST_CONTROL.md](COST_CONTROL.md) §5.
  - *Negative:* Hashing a large media file takes about 0.1–0.5s per checkpoint, which is negligible. Superseded folders use disk space until archival.

---

#### ADR-013: Dual First-Class Formats, ResearchPackage Reuse & QC-Gated Review

* **Status:** **APPROVED — Phase 0 baseline**
* **Decision:** Shorts and Long-form are first-class MVP outputs with versioned `shorts_v1` and `longform_v1` profiles. One immutable ResearchPackage revision may feed one Long-form video and multiple distinct Shorts through a human-approved ContentPlan. Shared research actual spend is recorded once. Long-form uses chapter/segment checkpoints and a fair bounded render queue. Script text is canonical for ASS captions; STT supplies timing and pronunciation checks. Reusable asset rights are recorded at asset level and each use is separately linked. A dedicated QC report and complete review package are prerequisites to `PENDING_REVIEW`.
* **Consequences:** Editorial duration targets, QC thresholds, format caps, host disk limits and timeouts remain configurable/TBD until approved and measured. Long-form paid work is blocked until a finite cap is configured. Automated checks never substitute for factual, editorial or rights approval.
