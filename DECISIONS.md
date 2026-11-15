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
  - *Positive:* $0.00 infrastructure cost; zero maintenance; atomic durability; effortless local backup (single `.db` file copy).
  - *Negative:* Write concurrency is serialized (**strictly one writer at a time**); WAL relies on shared memory (`.shm`) and local OS file locks, meaning **all participating processes must reside on the same physical host** (cannot be shared over network filesystems like NFS or SMB).
  - *Mitigation & Durable Recovery:* Configure `PRAGMA busy_timeout = 10000` and keep write transactions ultra-short (<5ms). On application restart, an automated recovery sweep queries SQLite for unfinished in-flight jobs (`RESEARCHING`, `SCRIPTING`, `VOICING`, `RENDERING`), transitions them to `RECOVERING`, and requeues them from their last valid disk checkpoint. Use SQLAlchemy 2.0 ORM to preserve a frictionless migration path to PostgreSQL if Phase 5 requires distributed multi-host clustering.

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
