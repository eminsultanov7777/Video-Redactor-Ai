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
* **Tool & API Access:**
  - SQLite Database Client (Read/Write on `jobs`, `tasks`, `cost_ledger`, `event_outbox`).
  - Budget Circuit Breaker Engine.
* **Internal States:** `IDLE`, `DISPATCHING_JOBS`, `MONITORING_BUDGET`, `EMERGENCY_HALT`.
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
* **Tool & API Access:**
  - Telegram Bot API Client.
  - Local Filesystem Reader (`storage/workspaces/{job_id}/preview.mp4`).
* **Internal States:** `IDLE`, `AWAITING_HUMAN_APPROVAL`, `PROCESSING_FEEDBACK`.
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
  - Executes local `faster-whisper` on generated audio to extract word-level timestamps.
  - Formats timed subtitle data into `captions.json`.
* **Tool & API Access:**
  - Online EdgeTTS Client / ElevenLabs API / Local Piper TTS Engine.
  - Local Whisper CTranslate2 Runner.
  - Workspace File Writer (`voice.mp3`, `captions.json`).
* **Internal States:** `IDLE`, `SYNTHESIZING_VOICE`, `EXTRACTING_TIMESTAMPS`.

##### Agent PC-03: `VisualCompositorAgent` (`pc_visual_compositor`)
* **Department:** Production Corporation
* **Role:** Lead motion designer and video renderer.
* **Responsibilities:**
  - Selects matching B-roll gameplay clips from `storage/shared/b_roll/`, strictly enforcing that all clips have active, verified records in the `media_rights_registry`.
  - Configures Remotion composition bundle with script, audio, and subtitle data.
  - Executes Remotion headless rendering subprocess under local resource locks.
* **Tool & API Access:**
  - Remotion CLI bridge (`npx remotion render`).
  - Shared Media Depot (Read-only) + `media_rights_registry` validator.
  - Local Render Mutex Lock.
* **Internal States:** `IDLE`, `PREPARING_COMPOSITION`, `RENDERING_FRAMES`, `AWAITING_MUTEX`.

##### Agent PC-04: `AudioMasterAgent` (`pc_audio_master`)
* **Department:** Production Corporation
* **Role:** Sound designer and final mastering engineer.
* **Responsibilities:**
  - Mixes synthesized voiceover with dynamic background music ducking (sidechain compression).
  - Inserts punchy sound effects (whooshes, hits, clicks) at exact subtitle emphasis timestamps.
  - Applies EBU R128 / -14 LUFS loudness normalization.
  - Encodes final `master.mp4` and compressed `preview.mp4`.
* **Tool & API Access:**
  - FFmpeg / FFprobe Subprocess Runner.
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
  - Uploads final `master.mp4` via YouTube Data API v3 (`videos.insert` dedicated 100 calls/day bucket).
* **Tool & API Access:**
  - YouTube Data API v3 Client.
  - TikTok Content Posting Client (or manual package exporter).
  - Database Status Updater.
* **Internal States:** `IDLE`, `FORMATTING_METADATA`, `UPLOADING_VIDEO`, `VERIFYING_URL`.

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

#### Strict Anti-Fakery Rule:
If a character in the 3D scene walks from Research Corp to Production Corp, it is because **the backend SQLite database just committed a transaction moving a job from `RESEARCHING` to `SCRIPTING`**. When no jobs are active, all avatars remain at rest in their idle stations. Real-time visual updates are delivered via Server-Sent Events (SSE) in Phase 5 from the `event_outbox` table.
