# Autonomous Agents, Departmental Roles & 3D City Avatars
## GTA VI Content Factory & AI Agent City

---

### 1. Agent Architecture & Governance Model

In the GTA VI Content Factory, an **Agent** is not an unbounded conversational bot. An Agent is a **specialized, state-driven software actor** defined by:
1. A strictly bounded departmental responsibility.
2. An isolated working sandbox.
3. Explicit Pydantic input and output data contracts.
4. Access to a specific, minimal set of deterministic tools and versioned AI skills.
5. A 1:1 mapping to a 3D avatar in the Babylon.js visual city (Phase 5), where avatar behavior is an **uncompromising reflection of real backend state transitions**.

```mermaid
graph TD
    subgraph Central Headquarters Building
        GOV[Governor Agent<br/>ID: chq_governor]
        GATE[Review Gate Agent<br/>ID: chq_review_gate]
    end

    subgraph Research Corporation Building
        SCOUT[Trend Scout Agent<br/>ID: rc_trend_scout]
        VERIFIER[Lore Verifier Agent<br/>ID: rc_lore_verifier]
        PITCHER[Topic Pitcher Agent<br/>ID: rc_topic_pitcher]
    end

    subgraph Production Corporation Building
        SCRIPT[Script Director Agent<br/>ID: pc_script_director]
        VOICE[Voice Engineer Agent<br/>ID: pc_voice_engineer]
        COMPOSITOR[Visual Compositor Agent<br/>ID: pc_visual_compositor]
        MASTER[Audio Master Agent<br/>ID: pc_audio_master]
    end

    subgraph Distribution & Analytics Building
        PUB[Publisher Agent<br/>ID: da_publisher]
        ANALYST[Telemetry Analyst Agent<br/>ID: da_telemetry_analyst]
    end

    GOV --> SCOUT
    SCOUT --> VERIFIER
    VERIFIER --> PITCHER
    PITCHER --> GOV
    GOV --> SCRIPT
    SCRIPT --> VOICE
    VOICE --> COMPOSITOR
    COMPOSITOR --> MASTER
    MASTER --> GATE
    GATE -->|Approved| PUB
    PUB --> ANALYST
    ANALYST -->|Feedback Loop| PITCHER
```

---

### 2. Departmental Agent Specifications

---

#### 2.1. Central Headquarters (CHQ)

##### Agent CHQ-01: `GovernorAgent` (`chq_governor`)
* **Department:** Central Headquarters
* **Role:** System executive, job dispatcher, and financial safety monitor.
* **Responsibilities:**
  - Evaluates queue depth and initiates new production cycles based on daily targets.
  - Monitors the `cost_ledger` and enforces daily cap ($1.50) dynamically clamped by remaining monthly budget ($50.00).
  - Persists structured `AgentCityEvent` messages to the SQLite `event_outbox` table.
  - Owns the **startup recovery sweep** ([ARCHITECTURE.md](ARCHITECTURE.md) §2.2.1). It runs only after the single-instance lock is held, kills orphaned child trees (matching both PID and creation time), increments `recovery_attempts` *before* resuming any work, and fails jobs that exceed `MAX_RECOVERY_ATTEMPTS`. It never auto-retries `PUBLISHING`.
  - Performs every job transition as a compare-and-set (`current_state` + `state_version`) inside `BEGIN IMMEDIATE`, through the single serialized writer.
  - Supervises department workers: catches per-job exceptions (marks the task `FAILED`, never lets them reach the `TaskGroup`) and restarts crashed supervisors with backoff.
  - Runs the daily verified database backup and rotation ([ARCHITECTURE.md](ARCHITECTURE.md) §2.2.4).
  - Budget checks reserve the estimated cost in the ledger inside the same write transaction as the check, so concurrent workers cannot both pass a nearly exhausted cap. Ledger semantics are owned by [COST_CONTROL.md](COST_CONTROL.md); this change is flagged there for review.
* **Tool & API Access:**
  - SQLite Database Client (Read/Write on `jobs`, `tasks`, `cost_ledger`, `event_outbox`) via the `DatabaseWriter`.
  - Budget Circuit Breaker Engine.
  - Process-tree terminator (`taskkill /PID <pid> /T /F`; Job Object containment), never kill-by-image-name.
* **Internal States:** `IDLE`, `RECOVERING_JOBS`, `DISPATCHING_JOBS`, `MONITORING_BUDGET`, `BACKING_UP`, `EMERGENCY_HALT`.
* **Escalation Path:** If daily spend exceeds \$1.50 or remaining monthly budget is exhausted, locks queue, transitions active jobs to `HOLD_BUDGET_EXCEEDED`, and dispatches high-priority Telegram alert.

##### Agent CHQ-02: `ReviewGateAgent` (`chq_review_gate`)
* **Department:** Central Headquarters
* **Role:** Human-in-the-Loop gateway administrator.
* **Responsibilities:**
  - Packages completed video previews, scripts, tags, and cost tallies.
  - Dispatches interactive review cards to the administrator's Telegram client.
  - Translates Telegram callback buttons into canonical job state transitions:
    - **[Approve & Publish]** → prompts for privacy selection (`unlisted` default, `public`, `private`) → job: `PENDING_REVIEW` → `APPROVED` → `PUBLISHING`
    - **[Request Revision]** → job: `PENDING_REVIEW` → `REVISION_REQUESTED` (requeues at `SCRIPTING`)
    - **[Reject & Archive]** → job: `PENDING_REVIEW` → `REJECTED`
  - Explicit human Telegram click is required before any privacy selection or state transition; never auto-publishes.
  - **Atomic, idempotent callbacks** ([ARCHITECTURE.md](ARCHITECTURE.md) §7):
    - `callback_data` carries `job_id` and `state_version`.
    - `[Approve & Publish]` changes no state; only the privacy click performs the single conditional `PENDING_REVIEW → APPROVED` transition.
    - Duplicate, stale, or racing callbacks (`rowcount == 0`) are answered "Already processed" with no side effects.
    - The keyboard is removed after a successful transition, and `answerCallbackQuery` is always called.
  - Authorizes **every** update, including callback queries, against `ADMIN_TELEGRAM_USER_ID` before handling.
  - Stores `review_message_id` so a restart never sends a duplicate review card.
  - Sends **publish verification cards** for `PUBLISH_VERIFICATION_REQUIRED` jobs (`[ Video is live: enter URL ]`, `[ Not uploaded: retry upload ]`, `[ Abandon ]`).
  - Sends the preview file with a read-only handle; it never holds the workspace files open beyond the upload.
* **Tool & API Access:**
  - Telegram Bot API Client (token as `SecretStr`; `httpx` logging at WARNING so the token-bearing URL is never logged).
  - Local Filesystem Reader (`%DATA_ROOT%\storage\workspaces\{job_id}\preview.mp4`).
* **Internal States:** `IDLE`, `AWAITING_HUMAN_APPROVAL`, `PROCESSING_FEEDBACK`, `AWAITING_PUBLISH_VERIFICATION`.
* **Escalation Path:** If human does not respond within 4 hours, sends reminder ping; never auto-publishes without human click.

---

#### 2.2. Research Corporation (RC)

##### Agent RC-01: `TrendScoutAgent` (`rc_trend_scout`)
* **Department:** Research Corporation
* **Role:** Social listener and raw lead harvester.
* **Responsibilities:**
  - Ingests feeds from permitted sources: official Rockstar Newswire RSS, YouTube Data API metadata (`search.list` within 100 calls/day dedicated bucket, `videos.list`), and permitted Reddit public sources (RSS/JSON without block evasion). Zero website scraping; zero User-Agent spoofing; no unauthorized caption downloads.
  - Normalizes raw post text and calculates freshness scores.
  - Computes SHA-256 URL hashes to discard previously processed posts.
* **Tool & API Access:**
  - Deterministic HTTP client (httpx with strict timeout, permitted endpoints only).
  - SQLite URL Cache & `topics` table writer.
* **Internal States:** `IDLE`, `SCANNING_FEEDS`, `INGESTING_LEADS`, `SLEEPING`.

##### Agent RC-02: `LoreVerifierAgent` (`rc_lore_verifier`)
* **Department:** Research Corporation
* **Role:** GTA VI lore compliance officer and hoax filter.
* **Responsibilities:**
  - Cross-examines harvested claims against the GTA VI verified lore SQLite FTS5 database.
  - Filters out known, debunked rumors (e.g. fake map leaks, unverified 2027 delays).
  - Flags claims as `VERIFIED_CANON`, `HIGH_PROBABILITY_SPECULATION`, or `DEBUNKED_HOAX`.
* **Tool & API Access:**
  - SQLite FTS5 Full-Text Search.
  - Deterministic BM25 Keyword Filter (dense vector embeddings deferred).
  - Tier 1 Catalog AI Model for edge-case semantic classification.
* **Internal States:** `IDLE`, `QUERYING_KNOWLEDGE_BASE`, `EVALUATING_CLAIMS`.

##### Agent RC-03: `TopicPitcherAgent` (`rc_topic_pitcher`)
* **Department:** Research Corporation
* **Role:** Content strategist and topic packaging editor.
* **Responsibilities:**
  - Formulates verified facts into structured `TopicPitch` objects.
  - Calculates deterministic viral potential scores based on upvotes, velocity, and keyword weights.
  - Generates 3 candidate video hook concepts per topic.
* **Tool & API Access:**
  - Tier 1 Catalog AI Model (`skills/v1/hook_generator.yaml`).
  - SQLite `topics` table writer.
* **Internal States:** `IDLE`, `SCORING_TOPICS`, `PACKAGING_PITCH`.

---

#### 2.3. Production Corporation (PC)

##### Agent PC-01: `ScriptDirectorAgent` (`pc_script_director`)
* **Department:** Production Corporation
* **Role:** Lead scriptwriter and scene architect.
* **Responsibilities:**
  - Consumes approved `TopicPitch` and executes `skills/v1/script_short.yaml` via Tier 2 Catalog AI Model.
  - Enforces strict mathematical spoken pacing: $115–130$ words for 45s (~$2.6–2.8$ words/sec); $130–140$ words for 50s; $145–155$ words for 58s.
  - Maps every spoken sentence to a corresponding B-roll gameplay tag (verified in `media_rights_registry`) and SFX trigger.
  - Runs deterministic script validation suite (`script_validator.py`).
* **Tool & API Access:**
  - AI Model Router (Tier 2 Catalog Primary, Secondary Fallback).
  - Script QA Validator.
  - Workspace File Writer (`storage/workspaces/{job_id}/script.json`).
* **Internal States:** `IDLE`, `SYNTHESIZING_SCRIPT`, `VALIDATING_PACING`, `REVISING`.

##### Agent PC-02: `VoiceEngineerAgent` (`pc_voice_engineer`)
* **Department:** Production Corporation
* **Role:** Audio technician and voice synthesis controller.
* **Responsibilities:**
  - Synthesizes script voiceover using online Microsoft EdgeTTS service (`en-US-ChristopherNeural`), commercial ElevenLabs, or local offline Piper TTS.
  - Executes local `faster-whisper` on generated audio to extract word-level timestamps, **in a separate Python child process** (`python -X utf8 -I -m src.media.whisper_worker`) under the heavy-media slot and a 180s timeout. A native crash fails only this task.
  - Formats timed subtitle data into `captions.json` (UTF-8, staged write).
  - Records checkpoint integrity: `voice.mp3` gets `input_sha256` = SHA-256(voiceover text + provider + voice ID), and `captions.json` gets `input_sha256` = `voice.mp3` checksum.
* **Tool & API Access:**
  - Online EdgeTTS Client / ElevenLabs API / Local Piper TTS Engine (Piper runs through the shared subprocess helper).
  - Whisper child-process worker (models from `%DATA_ROOT%\models`, offline).
  - Workspace File Writer (`voice.mp3`, `captions.json`) using staged `*.tmp-<hex>.<ext>` + fsync + `os.replace`.
* **Internal States:** `IDLE`, `SYNTHESIZING_VOICE`, `EXTRACTING_TIMESTAMPS`.

##### Agent PC-03: `VisualCompositorAgent` (`pc_visual_compositor`)
* **Department:** Production Corporation
* **Role:** Lead motion designer and video renderer.
* **Responsibilities:**
  - Selects matching B-roll gameplay clips from `storage/shared/b_roll/`, strictly enforcing that all clips have active, verified records in the `media_rights_registry`.
  - Configures Remotion composition bundle with script, audio, and subtitle data, written to `render_request.json` (a UTF-8 props file). Props are never passed inline on the command line.
  - Hard-links only rights-verified clips into the job's `render_public\` folder, which is the only public directory Remotion sees.
  - Executes the Remotion headless render under the heavy-media slot, with an explicit frame `concurrency` (default 2), a 600s timeout and the memory guard, and writes to `raw_render.tmp-<hex>.mp4`.
* **Tool & API Access:**
  - Remotion bridge: `node.exe renderers\remotion\render.mjs <render_request.json>` through the shared subprocess helper (absolute `node.exe`, no shell). **Never `npx`/`npx.cmd`.**
  - Shared Media Depot (Read-only, read-only file attribute) + `media_rights_registry` validator.
  - Heavy-media slot (`asyncio.Semaphore(1)`, shared with Whisper and FFmpeg mastering).
* **Internal States:** `IDLE`, `PREPARING_COMPOSITION`, `RENDERING_FRAMES`, `AWAITING_MUTEX`.

##### Agent PC-04: `AudioMasterAgent` (`pc_audio_master`)
* **Department:** Production Corporation
* **Role:** Sound designer and final mastering engineer.
* **Responsibilities:**
  - Mixes synthesized voiceover with dynamic background music ducking (sidechain compression).
  - Inserts punchy sound effects (whooshes, hits, clicks) at exact subtitle emphasis timestamps.
  - Applies EBU R128 / -14 LUFS loudness normalization.
  - Encodes final `master.mp4` and compressed `preview.mp4`.
  - Every FFmpeg call uses `-hide_banner -nostdin -y -loglevel error` with `stdin=DEVNULL`, and stderr goes to `logs\{task}.log`. Voice, music and SFX are passed with `-i` and referenced by stream index, never as Windows paths inside the filtergraph.
  - Outputs are staged as `master.tmp-<hex>.mp4` / `preview.tmp-<hex>.mp4` (the correct extension preserves format detection), verified with ffprobe, then `os.replace`d.
* **Tool & API Access:**
  - FFmpeg / FFprobe through the shared subprocess helper (absolute executable paths, no shell, mastering under the heavy-media slot, 300s timeout).
  - Workspace File Writer (`master.mp4`, `preview.mp4`).
* **Internal States:** `IDLE`, `MIXING_AUDIO`, `MASTERING_MP4`.

---

#### 2.4. Distribution & Analytics Corporation (DA)

##### Agent DA-01: `PublisherAgent` (`da_publisher`)
* **Department:** Distribution & Analytics
* **Role:** Social media syndicator and compliance officer.
* **Responsibilities:**
  - Verifies explicit human approval signature and chosen privacy status (`unlisted` default, `public`, `private`) in SQLite job record.
  - Generates SEO-optimized titles, descriptions, and hashtags.
  - Uploads final `master.mp4` via YouTube Data API v3 (`videos.insert` dedicated 100 calls/day bucket) using the **idempotent publishing protocol** ([ARCHITECTURE.md](ARCHITECTURE.md) §2.2.2; [DECISIONS.md](DECISIONS.md) ADR-011):
    1. Starts only from a committed `APPROVED` state.
    2. Embeds the `publish_marker` (generated in the `APPROVED → PUBLISHING` transition) in the description and a tag.
    3. Uses resumable uploads only, and persists `upload_session_uri` before sending the first byte.
    4. On failure, resumes the same session. If the session is gone, searches the uploads playlist for the marker.
    5. If there is no single confirmed match, moves to `PUBLISH_VERIFICATION_REQUIRED` and stops.
    6. **Never issues a second `videos.insert` without an explicit human click.**
  - Writes OAuth `youtube_token.json` atomically on every refresh, and keeps the previous token until the new one is verified.
* **Tool & API Access:**
  - YouTube Data API v3 Client (resumable upload; `playlistItems.list` for marker lookup).
  - TikTok Content Posting Client (or manual package exporter).
  - Database Status Updater (compare-and-set transitions only).
* **Internal States:** `IDLE`, `FORMATTING_METADATA`, `UPLOADING_VIDEO`, `RECONCILING_UPLOAD`, `VERIFYING_URL`, `AWAITING_PUBLISH_VERIFICATION`.

##### Agent DA-02: `TelemetryAnalystAgent` (`da_telemetry_analyst`)
* **Department:** Distribution & Analytics
* **Role:** Audience intelligence and performance auditor.
* **Responsibilities:**
  - Ingests 24-hour and 7-day view counts, like ratios, and Average Percentage Viewed (APV).
  - Computes topic retention scores and calibrates the initial US 18–34 audience demographic hypothesis.
  - Transmits feedback coefficients back to `TopicPitcherAgent` to tune viral scoring algorithms.
* **Tool & API Access:**
  - YouTube Analytics API Client.
  - SQLite Analytics Store.
* **Internal States:** `IDLE`, `FETCHING_METRICS`, `CALCULATING_RETENTION_SCORES`.

---

### 3. Babylon.js 3D City Visualization Protocol (Phase 5)

To ensure that the 3D visual city strictly mirrors reality with **zero fake animations**, agent states map directly to 3D avatar animations:

| Backend Agent State | 3D City Avatar Animation / Visual State | Building / World Location |
|---|---|---|
| `IDLE` | Sitting at personal departmental desk, idle keyboard posture. | Assigned Department Building |
| `SCANNING_FEEDS` / `EVALUATING` | Avatar standing before animated glowing data hologram. | Research Corp Terminal |
| `SYNTHESIZING_SCRIPT` | Rapid typing animation, monitor screen flashing blue code. | Production Corp Studio |
| `RENDERING_FRAMES` | Avatar in server control room, server rack LEDs blinking amber. | Production Corp Render Bay |
| `AWAITING_HUMAN_APPROVAL` | Avatar standing at Central HQ boardroom table, waiting alert above head. | Central Headquarters |
| `JOB_TRANSIT` | Avatar walks along outdoor pedestrian walkway between buildings. | Outdoor City Plaza |
| `EMERGENCY_HALT` | Red warning beacon rotating above building, avatar at attention. | Central Headquarters |
| `RECOVERING_JOBS` / `RECONCILING_UPLOAD` | Avatar reviewing a clipboard at the building entrance (only while the recovery sweep or upload reconciliation actually runs). | Central HQ / Distribution |
| `AWAITING_PUBLISH_VERIFICATION` | Publisher avatar at HQ boardroom with an amber "?" alert above head until the human confirms. | Central Headquarters |

#### Strict Anti-Fakery Rule:
If a character in the 3D scene walks from Research Corp to Production Corp, it is because **the backend SQLite database just committed a transaction moving a job from `RESEARCHING` to `SCRIPTING`**. When no jobs are active, all avatars remain at rest in their idle stations. Real-time visual updates are delivered via Server-Sent Events (SSE) in Phase 5 from the `event_outbox` table.
