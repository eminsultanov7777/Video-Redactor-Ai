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
* **Acceptance Criteria:** All 9 core Markdown documents authored, cross-linked with valid relative Markdown links (`[DOCUMENT.md](DOCUMENT.md)`), checked for internal consistency, and adhering to all project constraints.
* **Testing Requirements:** Documentation review for circular dependencies, missing constraints, and contradiction checks.
* **Estimated Cost Drivers:** $0.00 (Zero API cost).
* **Unverified Assumptions (TBD):** Assumption that SQLite WAL mode will sustain concurrent writes of 4 workers without thread lock bottlenecks (TBD — benchmark in P1).
* **Rollback & Recovery:** Revert Git commit to previous revision if architectural parameters are rejected.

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
  - `TSK-P1-DB-02.3`: Implement canonical finite state machine (FSM) transitions for jobs (`DRAFT_QUEUED`, `RESEARCHING`, `SCRIPTING`, `VOICING`, `RENDERING`, `PENDING_REVIEW`, `APPROVED`, `PUBLISHING`, `PUBLISHED`, `REVISION_REQUESTED`, `REJECTED`, `FAILED`, `RECOVERING`, `HOLD_BUDGET_EXCEEDED`) and tasks (`PENDING`, `RUNNING`, `COMPLETED`, `FAILED`, `SKIPPED`).
  - `TSK-P1-DB-02.4`: Implement Alembic migration harness for forward and backward schema changes.
  - `TSK-P1-DB-02.5`: Implement durable startup recovery reconciliation sweep (scans for interrupted jobs on backend restart, verifies workspace checkpoints, and requeues them safely without data loss; noting that `asyncio.TaskGroup` governs coroutine lifecycles during active runtime, while SQLite ensures durable state persistence across restarts).
  - `TSK-P1-DB-02.6`: Implement Event Outbox writer persisting immutable `AgentCityEvent` records to SQLite `event_outbox` table for all state transitions (real-time SSE streaming deferred to Phase 5).
* **Dependencies:** `TSK-P1-ENG-01`.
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
* **Dependencies:** `TSK-P1-ENG-01`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Workers cannot write outside their allocated workspace; path traversal attempts raise security errors; aborted writes leave zero corrupt files; cleanups preserve master outputs and logs.
* **Testing Requirements:** Security unit test verifying directory traversal attacks (`../../`) are blocked and raise `SecurityException`.
* **Estimated Cost Drivers:** Local disk I/O only ($0.00).
* **Unverified Assumptions (TBD):** Windows file lock behavior during rapid rename operations (TBD).
* **Rollback & Recovery:** Remove generated workspace folders.

#### `TSK-P1-TG-04`: Telegram Bot Control & Review Gateway
* **Subtasks:**
  - `TSK-P1-TG-04.1`: Implement Telegram Bot listener using `python-telegram-bot` (long polling in development, webhook ready).
  - `TSK-P1-TG-04.2`: Restrict bot access strictly to whitelisted `ADMIN_TELEGRAM_USER_ID`.
  - `TSK-P1-TG-04.3`: Implement `/status`, `/queue`, and `/budget` administrative commands.
  - `TSK-P1-TG-04.4`: Implement interactive video review card with video clip upload and inline keyboard enforcing canonical states: `[ Approve & Publish ]` (with privacy selection: `Unlisted` [default], `Public`, `Private`), `[ Request Revision ]`, and `[ Reject & Archive ]`.
* **Dependencies:** `TSK-P1-DB-02`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Unauthenticated users receive zero response; admin receives video clip with action buttons; clicking `Approve` transitions database state to `APPROVED`, prompts for privacy choice, then proceeds to `PUBLISHING`.
* **Testing Requirements:** Mock Telegram API test verifying callback query routing and payload validation.
* **Estimated Cost Drivers:** Telegram Bot API is 100% free; bandwidth for video uploads is local internet connection.
* **Unverified Assumptions (TBD):** Telegram 50MB file size limit for bot video uploads (TBD: ensure videos are compressed under 30MB).
* **Rollback & Recovery:** Disable bot runner; fall back to local CLI review command (`python -m src.cli.review`).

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
  - `TSK-P2-SCR-02.1`: Build Reddit RSS / public JSON feed reader for r/GTA6 and r/GamingLeaksAndRumours (respecting rate limits; zero block evasion).
  - `TSK-P2-SCR-02.2`: Build YouTube Data API v3 metadata discovery client (`search.list` within 100 calls/day dedicated bucket, `videos.list`, channel feeds). Exclude website scraping; exclude User-Agent rotation; do not attempt unauthorized caption downloads without OAuth ownership.
  - `TSK-P2-SCR-02.3`: Build RSS parser for official Rockstar Games Newswire.
  - `TSK-P2-SCR-02.4`: Stage Twitch and TikTok discovery connectors behind formal developer API access and policy verification. (Defer X/Twitter and GTAForums connectors until compliant data access is secured).
* **Dependencies:** `TSK-P1-ENG-01`, `TSK-P1-DB-02`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Connectors harvest incoming leads using official APIs and permitted RSS without block-evasion workarounds; leads correctly persist to SQLite `topics` table.
* **Testing Requirements:** VCR.py cassette tests recording and replaying mock API and RSS HTTP responses.
* **Estimated Cost Drivers:** $0.00 (Public RSS and YouTube Data API within free quotas).
* **Unverified Assumptions (TBD):** Permitted Reddit feed longevity and endpoint stability (TBD).
* **Rollback & Recovery:** Temporarily disable individual failing connectors via config flags.

#### `TSK-P2-DEDUP-03`: Deduplication, Deterministic Caching & Topic Scorer
* **Subtasks:**
  - `TSK-P2-DEDUP-03.1`: Implement SHA-256 URL and content normalization hash checking against previously processed items.
  - `TSK-P2-DEDUP-03.2`: Implement deterministic token/keyword set overlap (Jaccard similarity threshold: >0.75 = duplicate) against topics processed within the last 30 days (dense vector cosine similarity deferred).
  - `TSK-P2-DEDUP-03.3`: Implement deterministic viral scoring heuristic (Upvotes, Comment Velocity, Age Decay, Keyword Weighting).
  - `TSK-P2-DEDUP-03.4`: Output structured `TopicPitch` records to SQLite `topics` table.
* **Dependencies:** `TSK-P2-KB-01`, `TSK-P2-SCR-02`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Duplicate news items (e.g. 5 Reddit threads about the same tweet) resolve to exactly 1 candidate topic; zero duplicate topic jobs spawned.
* **Testing Requirements:** Unit test feeding 10 duplicate test posts with varying wording; assert 1 passes and 9 are discarded.
* **Estimated Cost Drivers:** $0.00 (Deterministic hashing and set operations).
* **Unverified Assumptions (TBD):** Jaccard token overlap threshold tuning for viral rumor rephrasings (TBD).
* **Rollback & Recovery:** Clear cache table in database.

#### `TSK-P2-MED-04`: Original Media Intake & Media Rights Registry
* **Subtasks:**
  - `TSK-P2-MED-04.1`: Create `media_rights_registry` database table schema (`media_id`, `job_id`, `source_url`, `creator`, `timestamps`, `rights_basis`, `permission_evidence`, `allowed_platforms`, `expiry`).
  - `TSK-P2-MED-04.2`: Implement media intake pipeline prioritizing user-owned original gameplay recordings and licensed/permitted material. (Explicitly prohibit any reliance on clip length <4s, zoom, overlays, or subtitles as automated fair-use justifications).
  - `TSK-P2-MED-04.3`: Configure pre-launch content strategy (curating official trailer/press assets, lore analysis, and hoax debunking); define launch-week coverage workflow for rapid intake; define post-launch workflow (ingesting user-owned original gameplay recordings following the November 19, 2026 release). **Launch readiness invariant:** the full automated production system is NOT guaranteed to be operational by November 19, 2026 — manual fallback workflows must be documented for each sub-pipeline.
  - `TSK-P2-MED-04.4`: Implement rights-validation gate ensuring no asset is passed to Remotion without an active, verified registry entry.
* **Dependencies:** `TSK-P1-DB-02`, `TSK-P1-FS-03`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Every media asset referenced in production has a verified rights record in `media_rights_registry`; unverified assets are rejected by the compositor. No reliance on clip length <4s, zoom, overlays, or subtitles as automatic fair-use justifications — all clips require verified registry entries regardless of transformation applied.
* **Testing Requirements:** Rights enforcement unit test asserting that unverified or expired assets throw `UnauthorizedMediaException`.
* **Estimated Cost Drivers:** Local storage only ($0.00).
* **Unverified Assumptions (TBD):** Volume of user-owned gameplay recordings available at launch (TBD).
* **Rollback & Recovery:** Remove unverified assets from the shared media depot.

---

### 5. Phase 3: Production Corporation & Media Rendering Pipeline

#### `TSK-P3-RTR-01`: Configurable Multi-Model AI Router & Model Catalog
* **Subtasks:**
  - `TSK-P3-RTR-01.1`: Implement unified `AIModelRouter` supporting OpenAI-compatible schema across providers (Groq, Poe, DeepSeek, OpenRouter).
  - `TSK-P3-RTR-01.2`: Implement a **configurable model catalog schema** (`config/model_catalog.yaml`) containing fields: `provider`, `model_id`, `availability_status`, `tested_at`, `pricing_snapshot`, and `fallback_priority`. (Zero hardcoded unverified model IDs).
  - `TSK-P3-RTR-01.3`: Implement fallback provider cascade with exponential retry and circuit breakers.
  - `TSK-P3-RTR-01.4`: Create versioned skills loader (`skills/v1/script_short.yaml`, `skills/v1/hook_generator.yaml`).
  - `TSK-P3-RTR-01.5`: Implement Phase 3 model availability and pricing verification check (verifies active endpoints and current per-token costs prior to live execution).
* **Dependencies:** `TSK-P1-DB-02`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Router loads valid active models from catalog; automatically falls back if primary provider fails; zero hardcoded unverified model IDs; all outputs match Pydantic models.
* **Testing Requirements:** Mock HTTP failure tests simulating provider 429/500 errors and verifying seamless fallback; schema validation tests on `model_catalog.yaml`.
* **Estimated Cost Drivers:** LLM token usage (target < $0.02 per script generation using verified Tier 2 catalog models).
* **Unverified Assumptions (TBD):** Active endpoint availability and pricing stability of target providers during implementation (TBD).
* **Rollback & Recovery:** Switch default model provider via catalog fallback priority flag.

#### `TSK-P3-SCR-02`: Scriptwriting & Scene Timing Synthesizer
* **Subtasks:**
  - `TSK-P3-SCR-02.1`: Author `skills/v1/script_short.yaml` optimized for high-retention GTA VI Shorts with strict pacing:
    - 45-second Short: $115–130$ spoken words (~$2.6–2.8$ words/sec).
    - 50-second Short: $130–140$ spoken words.
    - 58-second Short: $145–155$ spoken words.
  - `TSK-P3-SCR-02.2`: Implement 3-second hook generator (controversial question, visual mystery, or breaking revelation).
  - `TSK-P3-SCR-02.3`: Implement deterministic word count and pacing validator enforcing the exact word bounds above.
  - `TSK-P3-SCR-02.4`: Generate structured scene timeline specifying B-roll visual tags (matched to `media_rights_registry`), caption emphasis words, and sound effect cues.
* **Dependencies:** `TSK-P3-RTR-01`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Generated scripts fit strictly within target duration bounds; pass pacing validation without human edits.
* **Testing Requirements:** Synthetic script generation test validating 50 generated scripts against pacing and schema rules.
* **Estimated Cost Drivers:** ~$0.015 per generated script.
* **Unverified Assumptions (TBD):** Viewer retention impact of deterministic pacing rules (TBD).
* **Rollback & Recovery:** Roll back skill definition YAML to previous version.

#### `TSK-P3-AUD-03`: Voiceover Synthesis & Whisper Word Alignment
* **Subtasks:**
  - `TSK-P3-AUD-03.1`: Build TTS client supporting online EdgeTTS service (Microsoft online neural endpoint, zero API cost), commercial cloud (ElevenLabs / OpenAI TTS), and local offline Piper TTS.
  - `TSK-P3-AUD-03.2`: Implement audio cache keying on SHA-256 of voiceover text.
  - `TSK-P3-AUD-03.3`: Integrate Whisper (using `faster-whisper` locally or API) to extract precise word-level start/end timestamps.
  - `TSK-P3-AUD-03.4`: Output normalized `captions.json` containing word timestamps, capitalization, and punctuation.
* **Dependencies:** `TSK-P1-FS-03`, `TSK-P3-SCR-02`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Audio generated cleanly without clipping; word timestamps synchronized within 50ms of audio transients; online vs local offline fallbacks operate seamlessly.
* **Testing Requirements:** Audio alignment test comparing Whisper output against known ground-truth audio clips; mock test using valid uncompressed RIFF/WAV encoder (`wave` module) and valid MP3 test fixture.
* **Estimated Cost Drivers:** Online EdgeTTS = $0.00; ElevenLabs = ~$0.05–$0.15 per 45s script; local Piper & local Whisper = $0.00 direct cost.
* **Unverified Assumptions (TBD):** Host machine CPU/GPU capability for local `faster-whisper` inference speed (TBD).
* **Rollback & Recovery:** Fall back from cloud TTS to online EdgeTTS or local Piper + local Whisper if external APIs fail.

#### `TSK-P3-VID-04`: Remotion Video Rendering & Licensing Check
* **Subtasks:**
  - `TSK-P3-VID-04.1`: Scaffold Node.js Remotion project in `renderers/remotion/`.
  - `TSK-P3-VID-04.2`: Create dynamic 1080x1920 Shorts template (animated captions with bouncy word highlight, background B-roll switcher, subtle camera zoom, header bar).
  - `TSK-P3-VID-04.3`: Build Python-to-Remotion CLI bridge passing job parameters (`script.json`, `voice.mp3`, `captions.json`, `b_roll_manifest.json`).
  - `TSK-P3-VID-04.4`: Implement concurrency lock limiting simultaneous Remotion renders to 1 job.
  - `TSK-P3-VID-04.5`: Execute Remotion license eligibility check: verify our small team ($\le 3$ people) qualifies for Remotion's public **Free License** (which permits automation); confirm whether "Remotion for Automators" (Company License tier with $100/mo minimum) is required. Do not assume automated internal production automatically incurs $100/mo.
* **Dependencies:** `TSK-P1-FS-03`, `TSK-P2-MED-04`, `TSK-P3-AUD-03`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Remotion renders 45-second 1080x1920 60fps MP4 in under 90 seconds with zero frame drops; licensing eligibility verified before automated production launch.
* **Testing Requirements:** Headless render test executing mock job in CI environment, checking output video resolution and audio track.
* **Estimated Cost Drivers:** Local host CPU/GPU compute time ($0.00 direct API cost); Remotion license is $0.00 under Free License if $\le 3$ people; $100/mo minimum only if Company License required (TBD).
* **Unverified Assumptions (TBD):** Host machine RAM consumption during headless Chrome render (TBD); Remotion licensing eligibility confirmation (TBD).
* **Rollback & Recovery:** Re-render with lowered resolution (720p) or frame rate (30fps) if system memory limits exceeded; switch to HyperFrames if licensing terms require it.

#### `TSK-P3-FF-05`: FFmpeg Post-Processing, Audio Mix & Final Mastering
* **Subtasks:**
  - `TSK-P3-FF-05.1`: Implement deterministic FFmpeg pipeline for background music ducking (sidechain compression against voiceover).
  - `TSK-P3-FF-05.2`: Add sound effects (whoosh, pop, hit) at timestamps defined by script cues.
  - `TSK-P3-FF-05.3`: Apply loudnorm audio normalization (-14 LUFS for YouTube/TikTok).
  - `TSK-P3-FF-05.4`: Output final `master.mp4` and generate low-res 480p preview clip for Telegram approval.
* **Dependencies:** `TSK-P3-VID-04`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** `master.mp4` complies strictly with platform audio levels (-14 LUFS); video file size under 40MB; preview under 15MB.
* **Testing Requirements:** Automated FFprobe test asserting resolution, audio channels, loudness, and container integrity.
* **Estimated Cost Drivers:** Local CPU only ($0.00).
* **Unverified Assumptions (TBD):** FFmpeg sidechain ducking filter complexity and execution time on Windows (TBD).
* **Rollback & Recovery:** Re-run master step without audio ducking filter if FFmpeg encounters filtergraph error.

---

### 6. Phase 4: Distribution, Analytics & MVP Operational Rhythm

#### `TSK-P4-PUB-01`: Multi-Platform Publishing Module (YouTube Data API v3 & Manual TikTok)
* **Subtasks:**
  - `TSK-P4-PUB-01.1`: Implement YouTube Data API v3 client with OAuth2 token refresher adhering to current Google quota architecture:
    - Dedicated bucket: `videos.insert` (100 calls/day).
    - Dedicated bucket: `search.list` (100 calls/day).
    - Shared default pool: 10,000 units/day for other endpoints.
    - Supports direct uploads by unverified developer projects (per Google's November 2, 2026 reversal).
  - `TSK-P4-PUB-01.2`: Configure default upload privacy as `unlisted` for test uploads; enforce human Telegram approval with explicit target privacy choice (`unlisted`, `public`, `private`) before publishing.
  - `TSK-P4-PUB-01.3`: Implement automatic metadata generator (title, description, tags, hashtags, pinned first comment).
  - `TSK-P4-PUB-01.4`: Implement TikTok manual upload package generator with download link (staging automated TikTok Content Posting API behind developer approval).
* **Dependencies:** `TSK-P1-TG-04`, `TSK-P3-FF-05`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Video uploads only when database state is `APPROVED`; uploads with chosen privacy setting (`unlisted` default); respects dedicated 100 calls/day `videos.insert` bucket; transitions state to `PUBLISHED`.
* **Testing Requirements:** Dry-run test uploading to unlisted status on sandbox YouTube test channel to verify end-to-end delivery.
* **Estimated Cost Drivers:** YouTube Data API quota calls (within dedicated 100 uploads/day bucket; $0.00).
* **Unverified Assumptions (TBD):** TikTok API developer approval timeline for commercial apps (TBD: manual download flow provided).
* **Rollback & Recovery:** If API upload fails, save video locally and notify admin via Telegram with direct download link.

#### `TSK-P4-ANL-02`: Telemetry, Retention Analysis & Feedback Loop
* **Subtasks:**
  - `TSK-P4-ANL-02.1`: Build metrics ingestion worker polling YouTube Analytics API every 12 hours for published videos.
  - `TSK-P4-ANL-02.2`: Track 24-hour views, average percentage viewed (APV), like ratio, and subscriber conversion.
  - `TSK-P4-ANL-02.3`: Calculate topic category performance scores (e.g. "Map Leaks" vs "Character Lore") and calibrate the initial US 18–34 audience demographic hypothesis.
  - `TSK-P4-ANL-02.4`: Update Research Corp topic ranking weights based on retention performance.
* **Dependencies:** `TSK-P4-PUB-01`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** Performance data automatically links back to original `topic_id`; low-retention topics depress similar future topics.
* **Testing Requirements:** Mock analytics test verifying weighting adjustment calculations.
* **Estimated Cost Drivers:** YouTube Analytics API (within free quota).
* **Unverified Assumptions (TBD):** YouTube Analytics API reporting latency (typically 24–48 hours delay for retention graphs); audience demographic actuals vs initial 18–34 hypothesis (TBD).
* **Rollback & Recovery:** Retain default static heuristic weights if analytics feedback diverges.

#### `TSK-P4-OPS-03`: 7-Day MVP Production Trial Run & Benchmark Validation
* **Subtasks:**
  - `TSK-P4-OPS-03.1`: Execute 7-day continuous test validating the operational target of $\ge 2$ videos per day through an end-to-end benchmark including script editing, audio synthesis, Remotion rendering, and quality control.
  - `TSK-P4-OPS-03.2`: Monitor system stability, token burn, rendering times, and total production cost across all 7 cost categories (AI inference, subscriptions, voiceover, rendering compute, infrastructure, storage; Category C7 developer tools tracked separately outside runtime per-video metric).
  - `TSK-P4-OPS-03.3`: Enforce budget rules: daily spending cap of **$1.50** (clamped by remaining monthly budget of **$50.00**), per-job cap of **$0.75**, measuring actual cost against the **$0.50/video** target assumption.
  - `TSK-P4-OPS-03.4`: Conduct human review on 14 produced videos, documenting pass rate, quality control scores, and revisions needed.
  - `TSK-P4-OPS-03.5`: Deliver MVP Final Report validating unit economics and pipeline stability.
* **Dependencies:** `TSK-P4-PUB-01`, `TSK-P4-ANL-02`.
* **MVP vs Future:** **MVP Essential**.
* **Acceptance Criteria:** 14 videos successfully produced, approved, and scheduled over 7 days with zero unhandled system crashes; end-to-end 2 video/day target validated through full editing, rendering, and QC cycle within $1.50 daily cap.
* **Testing Requirements:** Operational reliability test; verify 99.5% uptime of backend scheduler.
* **Estimated Cost Drivers:** Total spend for 7-day trial strictly capped at $\le \$10.50$ across all APIs.
* **Unverified Assumptions (TBD):** Human reviewer availability for prompt Telegram approvals (TBD); empirical validation of the $\le \$0.50$/video unit cost assumption across all categories (TBD).
* **Rollback & Recovery:** Pause scheduler via `/pause` command in Telegram.

---

### 7. Phase 5: Babylon.js 3D Agent City (Post-MVP Expansion)

#### `TSK-P5-WEB-01`: Server-Sent Events (SSE) Real-Time Event Bus
* **Subtasks:**
  - `TSK-P5-WEB-01.1`: Implement FastAPI Server-Sent Events (SSE) route `/api/v1/events/stream` streaming records from the `event_outbox` table.
  - `TSK-P5-WEB-01.2`: Implement event publisher in job state machine dispatching `AgentCityEvent` payloads to connected SSE clients.
  - `TSK-P5-WEB-01.3`: Implement client connection registry with heartbeat ping and automatic disconnection cleanup.
* **Dependencies:** `TSK-P1-DB-02`.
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
