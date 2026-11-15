# Architecture Decision Records (ADR Master Log)
## GTA VI Content Factory & AI Agent City

---

### 1. ADR Governance & Status Index

This document formalizes every major architectural, technical, and operational decision made for the GTA VI Content Factory.

| ADR ID | Decision Title | Status | Impact Area |
|---|---|---|---|
| **ADR-001** | Core Backend Framework: Python 3.11+ & FastAPI | **APPROVED** | Central Backend |
| **ADR-002** | Primary Database: SQLite in WAL Mode for MVP | **APPROVED** | Persistence Layer |
| **ADR-003** | Video Rendering Engine: Remotion over HyperFrames for MVP | **APPROVED** | Media Pipeline |
| **ADR-004** | AI Routing Strategy: Multi-Tier Abstracted Model Router | **APPROVED** | AI Strategy |
| **ADR-005** | Human Review Gateway: Telegram Bot API over Custom Web UI | **APPROVED** | Operations & Review |
| **ADR-006** | Visualization Timing: Defer Babylon.js 3D City to Phase 5 | **APPROVED** | Frontend & UI |
| **ADR-007** | Task Queue Architecture: Asyncio TaskGroup + SQLite FSM | **APPROVED** | Worker Concurrency |
| **ADR-008** | Speech & Transcription: Local Whisper + EdgeTTS / ElevenLabs | **APPROVED** | Audio Pipeline |
| **ADR-009** | Make.com Role: Auxiliary Webhook Sink, Never Main Orchestrator | **APPROVED** | Integration Boundary |
| **ADR-010** | Windows 11 Host Runtime: DATA_ROOT, Single Instance, Process-Tree Containment | **APPROVED** | Host Reliability |
| **ADR-011** | Publishing Idempotency: Resumable Uploads, Markers & Human Verification | **APPROVED** | Distribution |
| **ADR-012** | Checkpoint Integrity: Input-Hashed Artifacts & Revision Invalidation | **APPROVED** | Recovery |

> **Audit amendment (Windows Reliability Audit, Phase 0):** ADR-002, ADR-003, ADR-005, ADR-007 and ADR-008 carry *Reliability Amendment* bullets, and ADR-010 to ADR-012 are new. Implementation details live in [ARCHITECTURE.md](ARCHITECTURE.md) §2.1–§3.4, §4 and §7.

---

### 2. Architectural Decision Records

---

#### ADR-001: Core Backend Framework — Python 3.11+ and FastAPI

* **Status:** **APPROVED**
* **Context:** The system requires an asynchronous, highly maintainable central backend capable of coordinating scrapers, executing AI Model Router queries, running mathematical heuristics, invoking CLI tools (FFmpeg, Whisper), and serving SSE event streams (Phase 5 only).
* **Considered Alternatives:**
  1. *Node.js (NestJS / Express):* Excellent async I/O, native JavaScript for Remotion integration, but weaker for local data analysis, machine learning libraries, and media processing bindings.
  2. *Go (Golang):* Exceptional performance and minimal memory footprint, but slower development iteration speed for rapid prompt tuning and lacks native Whisper/PyTorch ecosystems.
  3. *Python 3.11+ & FastAPI:* Native ecosystem for Whisper (`faster-whisper`), PyTorch, BeautifulSoup, and Pydantic v2; high async throughput; outstanding developer velocity.
* **Decision:** Adopt **Python 3.11+ with FastAPI and Uvicorn**.
* **Consequences:**
  - *Positive:* Direct integration with Python AI/ML libraries; single-language backend for scraping, data modeling, and orchestration; Pydantic v2 provides blazingly fast deterministic data validation.
  - *Negative:* Python CPU-bound tasks can block the event loop if not offloaded to `run_in_executor` or background subprocesses.
  - *Mitigation:* Heavy media processing (FFmpeg, Remotion renders, Whisper inference) is strictly executed in non-blocking worker subprocesses.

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

    *Alembic note:* SQLite migrations require `render_as_batch=True`, and every migration is preceded by a verified backup. `alembic check` detects model/migration drift; it is **not** an integrity check.

---

#### ADR-003: Video Rendering Engine — Remotion Selected over HyperFrames for MVP

* **Status:** **APPROVED**
* **Context:** Automated video creation requires programmatic assembly of dynamic typography (bouncy subtitles), animated progress bars, background gameplay B-roll switching, sound effect triggers, and motion overlays.
* **Considered Alternatives:**
  1. *Raw FFmpeg Complex Filtergraphs:* Zero memory overhead and native speed, but designing responsive, modern kinetic typography, smooth easing curves, and animated graphics in FFmpeg filter syntax is fragile, difficult to maintain, and slow to iterate.
  2. *HyperFrames:* Rust/Canvas-based headless video renderer; very fast rendering and lower RAM usage; however, ecosystem is young with limited pre-built subtitle packages and a smaller community.
  3. *Remotion (React 18 + Node.js + Chromium):* Industry standard for programmatic video; massive component ecosystem; native `@remotion/captions` for word-by-word highlighted text; interactive local preview in browser via Remotion Studio.
* **Decision:** Select **Remotion** as the primary rendering engine for MVP, subject to license eligibility verification.
* **Consequences:**
  - *Positive:* Rapid development of gorgeous, high-retention video templates using standard React, CSS, and Tailwind; instant visual debugging via Remotion Studio (`npx remotion preview`).
  - *Negative:* Chromium headless instances consume ~1.5GB RAM per render; rendering is slower than native Rust/Canvas compositing (~1.2x real-time).
  - *Licensing Verification Requirement:* Remotion's public terms grant a **Free License** to eligible individuals and small organizations of up to 3 people, explicitly permitting automated video generation. "Remotion for Automators" is a feature tier for Company License holders (organizations with >3 people) with a $100/month minimum. Our small project does not assume a $100/mo fee automatically; an eligibility check will be conducted prior to production deployment to confirm team size ($\le 3$) and non-competing terms.
  - *Mitigation:* Restrict video rendering concurrency to $N=1$ simultaneous worker on the host machine; abstract the rendering interface (`IVideoRenderer`) so HyperFrames can be introduced seamlessly in future phases if scaling demands higher throughput or licensing terms require it.
  - *Reliability Amendment (Windows Audit):*
    - **Invocation:** The backend never invokes `npx`/`npx.cmd`, because Windows routes `.cmd` shims through `cmd.exe` quoting. It runs `node.exe renderers\remotion\render.mjs <render_request.json>`, a project-owned entry script around `@remotion/renderer`, and passes **all props through a JSON file**.
    - **Concurrency:** Bounded at two levels: one render job at a time through a shared "heavy-media slot" that also excludes Whisper and FFmpeg mastering, and an explicit Remotion frame `concurrency` (default 2, range 1–4) instead of the CPU-based default.
    - **Memory:** 4K sources are proxied to 1080p at intake and rendered with `<OffthreadVideo>`. A `GlobalMemoryStatusEx` memory guard kills the render tree under pressure.
    - **Trade-off:** Lower peak throughput, but 2–10 videos/day needs well under one render-hour per day.

---

#### ADR-004: AI Routing Strategy — Configurable Multi-Tier Model Router

* **Status:** **APPROVED**
* **Context:** Relying on a single proprietary AI provider creates severe single-point-of-failure risks, vulnerability to price hikes, and unnecessary token costs for low-complexity tasks. Hardcoding model IDs leads to rapid deprecation failures.
* **Considered Alternatives:**
  1. *Single Provider Direct Integration (e.g., OpenAI API only):* Simple implementation, but high token costs and zero resilience during outages.
  2. *Heavy Orchestration Frameworks (LangChain / CrewAI / AutoGen):* Over-engineered abstraction layers with massive dependency trees, frequent breaking changes, and high hidden token overhead (excessive chat history reflection).
  3. *Custom Lightweight AIModelRouter with Declarative Catalog:* Direct HTTP client implementing OpenAI-compatible specs across Groq, Poe, DeepSeek, and OpenRouter, driven by `config/model_catalog.yaml` with explicit tiering (Tier 0 to Tier 3) and automatic circuit breakers.
* **Decision:** Implement a **custom, lightweight `AIModelRouter`** with a configurable model catalog and versioned YAML skills.
* **Consequences:**
  - *Positive:* Script generation costs minimized (target < $0.02 using verified Tier 2 catalog models); automatic failover in <1.5s; full token transparency; zero hardcoded unverified model IDs.
  - *Negative:* Requires maintaining provider adapter configs and API key credentials across multiple services.
  - *Mitigation:* Centralize all provider configurations in `config/model_catalog.yaml`, require model availability and pricing verification during Phase 3, and enforce strict Pydantic output validation.

---

#### ADR-005: Human Review Gateway — Telegram Bot API over Custom Web UI

* **Status:** **APPROVED**
* **Context:** The MVP requires human verification before publishing (reviewing script, video clip, tags, and cost). Building, securing, and maintaining a custom web frontend with authentication, video streaming, and mobile responsiveness would delay MVP launch by weeks.
* **Considered Alternatives:**
  1. *Custom Next.js / React Admin Web Dashboard:* Fully customizable, but requires frontend hosting, mobile optimization, authentication security, and continuous maintenance.
  2. *Email Notifications with Webhook Links:* Asynchronous, but slow mobile review experience and lacks instant interactive action buttons.
  3. *Telegram Bot API:* 100% free; instant mobile push notifications; native video streaming and playback right in the mobile app; interactive inline keyboard buttons (`Approve`, `Revise`, `Reject`).
* **Decision:** Adopt **Telegram Bot API** as the primary human-in-the-loop terminal for MVP, enforcing canonical state machine transitions.
* **Consequences:**
  - *Positive:* Zero frontend development time; instant mobile approvals anywhere; built-in security via Telegram user ID whitelisting; free video file delivery.
  - *Canonical State Integration:* `[ Approve & Publish ]` prompts the admin for an explicit target privacy choice (`unlisted` default, `public`, `private`), transitioning Job status from `PENDING_REVIEW` to `APPROVED` -> `PUBLISHING`. `[ Request Revision ]` transitions to `REVISION_REQUESTED`. `[ Reject & Archive ]` transitions to `REJECTED`.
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
  2. *Temporal / Airflow:* Heavy enterprise workflow engines; massive overkill for an MVP with 2–10 videos per day.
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
    2. **Bounded recovery:** The startup sweep increments `jobs.recovery_attempts` in the same transaction that moves a job to `RECOVERING`, *before* resuming work. If `MAX_RECOVERY_ATTEMPTS` (default 2) is exceeded, the job goes to `FAILED` and is never requeued automatically. This stops poison jobs, such as one that OOMs the host, from crash-looping on every restart.
    3. **Interrupted publishing:** `PUBLISHING` is never auto-retried (ADR-011).
    4. **Cancellation:** Cancellation always kills child process trees (ADR-010).

---

#### ADR-008: Speech & Transcription — Local Whisper + Online EdgeTTS / Premium ElevenLabs / Offline Piper

* **Status:** **APPROVED**
* **Context:** The audio pipeline requires fast, natural-sounding voiceover synthesis and accurate word-level subtitle alignment.
* **Considered Alternatives:**
  1. *100% Cloud APIs (ElevenLabs + OpenAI Whisper API):* High quality, but burns ~$0.05–$0.20 per video, raising monthly bills unnecessarily.
  2. *Open-Source Offline Only (Piper TTS + Local Whisper):* Zero cost, but some open-source TTS voices sound robotic and reduce viewer retention.
  3. *Hybrid Model (Online EdgeTTS / Local faster-whisper default; ElevenLabs premium; Piper offline):* EdgeTTS provides free, high-naturalness online neural voices; local Whisper extracts millisecond word timestamps at $0.00; ElevenLabs is reserved for premium releases; Piper provides genuine offline speech synthesis.
* **Decision:** Adopt the **Hybrid Audio Pipeline: Online EdgeTTS + local `faster-whisper` as default, ElevenLabs as premium tier, and Piper TTS as genuinely local offline fallback**.
* **Consequences:**
  - *Positive:* Standard video audio costs are **$0.0000**; latency is minimized; offline resilience is high.
  - *Clarification on EdgeTTS:* EdgeTTS is an **online Microsoft cloud service**, not a local engine. It requires active internet connectivity.
  - *Negative:* EdgeTTS is an undocumented Microsoft online service that could change; local Whisper requires CPU/GPU resources on host.
  - *Mitigation:* Encapsulate TTS in an adapter pattern supporting OpenAI TTS, ElevenLabs, and Piper (100% local and offline) as instant drop-in fallbacks.
  - *Reliability Amendment (Windows Audit):*
    - **Process isolation:** `faster-whisper` runs in a **separate Python child process** (`python -X utf8 -I -m src.media.whisper_worker`), not inside the FastAPI process. CTranslate2 inference blocks for seconds, and a native crash (for example a missing CUDA/cuDNN DLL on Windows) must not take down the backend and the review gateway.
    - **Models:** Pre-provisioned to `%DATA_ROOT%\models` and loaded offline. The default is CPU `int8`; CUDA is opt-in after a smoke test.
    - **Trade-off:** About 1–3s of model-load overhead per job, acceptable at the target volume.

---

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
  - *Mitigation:* Implement native YouTube and TikTok publishing connectors in Python (Phase 4).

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
  1. All mutable runtime state lives under a validated, configurable `DATA_ROOT` (default `C:\GTA6CF\`): local NTFS, ASCII path, ≤60 characters, and outside OneDrive and the repository.
  2. A single-instance `filelock` on `%DATA_ROOT%\run\backend.lock`, plus a PID file. Exactly one Uvicorn worker, and no `--reload` in production.
  3. The backend assigns itself to a Job Object with `KILL_ON_JOB_CLOSE` (`ctypes`), so every descendant dies with it. Per-task termination uses `taskkill /PID <pid> /T /F`. Processes are never killed by image name.
  4. One subprocess helper: absolute executables, `shell=False`, no `.cmd` shims, arguments carry file paths only, stdout/stderr go to log files, `stdin=DEVNULL`, and it is event-loop independent (`Popen` + `asyncio.to_thread`).
  5. Staged writes use `<stem>.tmp-<hex><ext>` in the same directory, then fsync, verify, and `os.replace` with a bounded `PermissionError` retry.
  6. UTF-8 everywhere (`-X utf8`, explicit `encoding="utf-8"`).
  7. Secrets live in `%DATA_ROOT%\secrets\`, use `SecretStr`, are redacted from logs, and are not inherited by child processes.
* **Consequences:**
  - *Positive:* Uses only the standard library (`ctypes`, `subprocess`, `os`, `stat`, `shutil`, `sqlite3`) plus the already-planned `filelock`. Crash-safe cleanup of Chromium/FFmpeg trees. No OneDrive interference with live data.
  - *Negative:* About 100 lines of Windows-specific `ctypes` code (Job Object, `GlobalMemoryStatusEx`, `SetThreadExecutionState`, volume check) that needs its own tests. POSIX portability needs a small platform shim.
  - *Trade-off accepted:* The Job Object kills children when the backend exits, which means a deliberate restart also aborts an in-flight render. This is intended: recovery resumes from the last valid checkpoint (ADR-012).

---

#### ADR-011: Publishing Idempotency — Resumable Uploads, Markers & Human Verification

* **Status:** **APPROVED**
* **Context:** `videos.insert` is not idempotent. Retrying after a crash or an ambiguous network failure can create a duplicate public video and consumes the 100/day upload bucket. Job state alone cannot tell whether YouTube received the file.
* **Considered Alternatives:**
  1. *Blind retry on failure:* Simple, but creates duplicate public videos. Rejected.
  2. *Never retry; always ask the human:* Safe, but noisy for routine transient failures.
  3. *Persisted resumable session + marker-based detection + human escalation on uncertainty.*
* **Decision:** Adopt alternative 3 ([ARCHITECTURE.md](ARCHITECTURE.md) §2.2.2):
  1. Generate a `publish_marker` in the `APPROVED → PUBLISHING` transition and embed it in the description and a tag.
  2. Use resumable uploads only, and persist the session URI before sending bytes.
  3. On ambiguity, query the session status and resume. If the session is gone, look up the marker in the uploads playlist (1 unit, default pool).
  4. If there is no single confirmed match, go to the new state `PUBLISH_VERIFICATION_REQUIRED` and ask the human.
  5. A fresh `videos.insert` happens only after a human click, and always with a new marker.
* **Consequences:**
  - *Positive:* No automatic duplicate uploads. Transient failures still self-heal by resuming.
  - *Negative:* Adds one canonical job state and four `jobs` columns. A small number of uncertain cases need a human tap.
  - *Trade-off:* A video that uploaded successfully but is not yet listed (listing delay) is escalated instead of auto-confirmed. We accept the occasional extra tap in exchange for zero duplicate publishes.

---

#### ADR-012: Checkpoint Integrity — Input-Hashed Artifacts & Revision Invalidation

* **Status:** **APPROVED**
* **Context:** Phase 0 resumed jobs whenever a checkpoint file "exists and is intact". After `REVISION_REQUESTED`, the old `voice.mp3` and `captions.json` still exist, so recovery could pair new visuals with audio from a previous script.
* **Decision** ([ARCHITECTURE.md](ARCHITECTURE.md) §2.2.3):
  - **Validity rule:** A checkpoint is valid only if its `assets` row has `is_valid = 1` for the current `revision`, the file's SHA-256 and size match, its `input_sha256` matches the freshly computed hash of its upstream inputs, and (for media) it passes `ffprobe`.
  - **Revisions:** A revision increments `jobs.revision` and invalidates every downstream asset in the same transaction. The files are moved to `superseded\r{n}\` instead of being deleted.
* **Consequences:**
  - *Positive:* Correct audio/video pairing after revisions and crashes. No regeneration of valid work, preserving the cost-saving goal in [COST_CONTROL.md](COST_CONTROL.md) §5.4.
  - *Negative:* Hashing a large media file takes about 0.1–0.5s per checkpoint, which is negligible. Superseded folders use disk space until archival.
