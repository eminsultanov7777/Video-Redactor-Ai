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

#### 2.2. Database & Persistence Layer (SQLite WAL)
To avoid the operational cost and memory footprint of running PostgreSQL and Redis servers during Phase 0–4, the architecture adopts **SQLite 3 in Write-Ahead Logging (WAL) mode**.

* **Pragmas Configured on Connection:**
  ```sql
  PRAGMA journal_mode = WAL;
  PRAGMA synchronous = NORMAL;
  PRAGMA foreign_keys = ON;
  PRAGMA busy_timeout = 10000;
  PRAGMA cache_size = -64000; -- 64MB memory cache
  ```
* **Concurrency Model & Writer Constraints:** SQLite WAL mode permits **unlimited concurrent readers, but strictly only one writer at a time**. Write transactions are serialized through short, atomic operations (<5ms), supported by a connection pool busy timeout of 10,000ms to eliminate `SQLITE_BUSY` database lock errors under normal load.
* **Same-Host Requirement:** SQLite WAL relies on shared memory (`.shm`) and OS-level file locks. Therefore, **all accessing processes must reside on the same physical host**. SQLite WAL cannot be safely mounted or accessed across network filesystems (e.g., NFS, SMB, or distributed object mounts).
* **Durable Job Recovery After Restarts:** Because job persistence is decoupled from in-memory task runners, unexpected process terminations (crashes, power interruptions, restarts) cannot corrupt job state. On application startup, the backend runs an automated recovery reconciliation sweep:
  1. Identifies any jobs flagged in non-terminal, in-flight states (`RESEARCHING`, `SCRIPTING`, `VOICING`, `RENDERING`).
  2. Inspects disk workspace checkpoints (`storage/workspaces/{job_id}/`).
  3. Transitions interrupted jobs to `RECOVERING` and automatically requeues them at their last valid checkpoint (e.g., resuming render without re-running scriptwriting if `voice.mp3` and `script.json` are intact).
* **Migration Safeguard:** All schema definitions utilize SQLAlchemy 2.0 / Alembic models. If write throughput or multi-host distribution requires it in Phase 5+, the data layer switches to PostgreSQL by updating the connection string without rewriting business logic.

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
        string approved_by
        string privacy_status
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
        string file_path
        string checksum_sha256
        int file_size_bytes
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

##### Canonical Task Status Register
* `PENDING`: Task queued, dependencies unresolved.
* `RUNNING`: Actively processing inside worker sandbox.
* `COMPLETED`: Successfully finished with verified output artifacts.
* `FAILED`: Task raised exception or timed out.
* `SKIPPED`: Task bypassed due to upstream condition.

---

### 3. Concurrency, Storage & Isolation Model

#### 3.1. Filesystem Layout
To guarantee zero accidental file collisions across parallel workers, the storage layer is strictly partitioned:

```
c:\Users\User\Documents\Projects\GTA6-Content-City\
├── data/
│   ├── factory.db              # Primary SQLite database (WAL enabled)
│   ├── factory.db-wal          # SQLite write-ahead log
│   ├── knowledge_base/         # Indexed GTA VI lore, leaks, scripts
│   └── cache/                  # Deduplication caches, URL hashes
├── storage/
│   ├── shared/                 # READ-ONLY shared assets (logos, SFX, overlays)
│   │   ├── b_roll/             # Curated GTA VI trailer clips (1080p/4K)
│   │   ├── music/              # Royalty-free music tracks
│   │   ├── sfx/                # Sound effects (whoosh, hit, notification)
│   │   └── fonts/              # Typography for subtitles & overlays
│   ├── workspaces/             # READ-WRITE ISOLATED WORKSPACES
│   │   ├── job_20261115_001/   # Dedicated sandbox for Job 001
│   │   │   ├── inputs/         # Raw topic data & prompt context
│   │   │   ├── script.json     # Generated script and scene timings
│   │   │   ├── voice.mp3       # Synthesized voiceover
│   │   │   ├── captions.srt    # Whisper-extracted timed subtitles
│   │   │   ├── frames/         # Intermediate render outputs
│   │   │   └── master.mp4      # Final assembled master video
│   │   └── job_20261115_002/   # Dedicated sandbox for Job 002
│   └── published/              # Immutable archive of approved, published videos
```

#### 3.2. Worker Isolation & File Safety Rules
1. **Application-Level Scoped Workspaces:** A worker assigned to `job_id` is granted write permissions **strictly inside** `storage/workspaces/{job_id}/`. Directory traversal attempts (`../`) and unauthorized path access are validated and rejected at the application layer. (Hardened OS-level containerization via Docker or cgroups is an optional future enhancement).
2. **Read-Only Shared Assets:** Media assets in `storage/shared/` can only be read, never overwritten, edited, or moved by workers.
3. **Atomic Writes:** All critical file writes follow the atomic staging pattern:
   - Worker writes output to `target_file.ext.tmp`.
   - On completion and verification (e.g., checksum match), an atomic OS rename changes `target_file.ext.tmp` to `target_file.ext`.
4. **OS-Level File Locking:** Where shared state must be read or updated (such as appending to knowledge base indices), workers acquire an exclusive OS lock using the Python `filelock` package with a strict 5-second timeout.

---

### 4. Video Rendering Engine: Remotion vs HyperFrames

A critical architectural decision in the media pipeline is the selection of the video rendering engine. The two primary candidates have been comprehensively evaluated:

| Architectural Metric | Remotion | HyperFrames |
|---|---|---|
| **Underlying Technology** | React 18, TypeScript, Node.js, Chromium/Puppeteer | Modern Web Canvas / Rust / Headless Compositor |
| **Rendering Mechanism** | Headless Chrome frames exported via Puppeteer to FFmpeg | Native canvas/WASM rendering piped directly to FFmpeg |
| **System Resource Footprint** | **High** (~1.2GB–2.0GB RAM per headless Chromium instance) | **Moderate to Low** (~300MB–600MB RAM) |
| **Render Speed (1080x1920 Short)** | ~1.2x to 1.8x real-time (45s video renders in ~55–80s) | ~2.5x to 4.0x real-time (45s video renders in ~20–35s) |
| **Ecosystem & Component Maturity** | **Extremely High** (Massive library, Tailwind, typography tools, community packages) | **Emerging** (Smaller community, fewer pre-built UI components) |
| **Templating Flexibility** | Full React component ecosystem, JSX, SVG animations, CSS modules | Code-driven JSON/JS canvas templates |
| **Licensing** | Public Pricing: **Free License** for eligible individuals and small entities of up to 3 people (including automation). "Remotion for Automators" applies to Company License users (>3 people) with a $100/mo minimum. | MIT / Open Source or specific vendor license |
| **Deterministic Frame Rendering** | 100% deterministic (frame-by-frame clock control) | Highly deterministic |
| **Installation & Maintenance** | Requires Node.js LTS, Chromium binary, npm packages | Lightweight binary or Node runner |

#### Decision & Recommendation for MVP:
1. **MVP Engine Selection:** **Remotion**.
   - *Rationale:* In Phase 0–3, rapid iteration of subtitle animations, visual effects, progress bars, sound effect syncing, and text callouts is paramount. Remotion's mature React-based ecosystem allows instantaneous template creation, robust subtitle formatting (`@remotion/captions`), and visual previewing via the Remotion Studio web UI (`npx remotion preview`).
2. **Performance Mitigation:** Worker concurrency for Remotion render jobs will be clamped to $N=1$ simultaneous render to prevent memory pressure on the host machine.
3. **Licensing Eligibility Check:** Remotion's public terms allow eligible individuals and small organizations of up to 3 people to use the Free License, including automated video generation. "Remotion for Automators" is a feature tier for Company License holders with a $100/month minimum. Our small project does not assume a $100/month fee automatically; an eligibility check will be conducted prior to production deployment to confirm team size ($\le 3$) and non-competing terms.
4. **Future Migration Path (Phase 4+):** If monthly volume scales beyond 10 videos/day, entity size exceeds 3 people, or server compute costs become a bottleneck, the rendering layer is abstracted behind a standard interface (`IVideoRenderer`), enabling a zero-downtime swap to HyperFrames.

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
    CHQ->>CHQ: Transition State: APPROVED -> PUBLISHING
    CHQ->>YT: Upload Master Video (videos.insert bucket)
    YT-->>CHQ: Video ID & Published URL
    CHQ->>CHQ: Transition State: PUBLISHED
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
* **Administrative Commands:**
  - `/status` — Displays active jobs, queue depth, and health of worker pools.
  - `/budget` — Displays daily spend (vs $1.50 cap), monthly spend (vs $50.00 cap), and remaining balance.
  - `/force_trigger [topic]` — Manually initiates a high-priority breaking news job.

---

### 8. External Integration Boundaries & Tool Separation

* **Make.com Restriction:** Make is strictly restricted to secondary webhook fanouts (e.g., copying published video links to Notion or Discord). **Make must never orchestrate core pipelines, handle file blobs, or execute AI logic.**
* **Development vs Runtime Tools:** IDE coding assistants (Antigravity, Codex, Claude Code) are developer-time authoring tools only. Production runtime uses direct, programmatically authenticated HTTP clients against the `AIModelRouter`.
