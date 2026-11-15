# GTA VI Content Factory & AI Agent City
## Master Plan & Strategic Roadmap (Phase 0 Blueprint)

---

### 1. Executive Summary & Vision

The **GTA VI Content Factory & AI Agent City** is an autonomous, cost-engineered digital media studio purpose-built to research, produce, review, and distribute high-engagement GTA VI video content targeting the English-speaking US gaming demographic (initial audience hypothesis: US gamers aged 18–34, subject to validation via incoming platform analytics).

The project operates under a strict dual-reality design:
1. **The Backend Engine (Content Factory):** A deterministic, highly auditable Python/FastAPI backend backed by SQLite (WAL mode), utilizing asynchronous worker pools, application-level isolated workspaces, an intelligent multi-tier AI Model Router with a configurable model catalog, and an automated media synthesis pipeline (Whisper, FFmpeg, and a dedicated programmatic video rendering engine).
2. **The Visual Interface (3D Agent City - Phase 5):** A real-time, browser-based 3D isometric city built with Babylon.js. Buildings represent operational departments, and animated 3D characters represent autonomous agents. Crucially, **the 3D visualization is an event-driven view layer reflecting genuine backend transactions and state changes—it never performs decorative, fake, or ungrounded animations.** Real-time streaming (via Server-Sent Events) is deferred to Phase 5, while lifecycle events are durably persisted in an SQLite Event Outbox table from Phase 1.

The primary production milestone is an operational target of **at least 2 high-retention short/medium-form videos per day** (YouTube Shorts, TikTok, Instagram Reels), to be rigorously validated through an end-to-end benchmark encompassing topic curation, script editing, rendering, and quality control once the system is stable.

#### 1.1. GTA VI Release Timeline & Phased Content Strategy
Rockstar Games has officially established the GTA VI release date as **November 19, 2026**. Content production is phased strategically around this milestone:
* **Pre-Launch Strategy (Months leading up to Nov 19, 2026):** Focus on verified official Trailer breakdowns, Rockstar Newswire analysis, Vice City mapping reconstructions, character lore histories (Jason & Lucia), and debunking unverified hoaxes using the FTS5 Knowledge Base.
* **Launch-Week Strategy (Nov 19 – Nov 26, 2026):** Rapid-fire coverage of official launch announcements, Day-1 feature highlights, performance settings, and verified Easter eggs.
* **Post-Launch Workflow:** Direct intake and cataloging of **user-owned original gameplay recordings** into the Media Rights Registry, powering gameplay guides, mechanics deep-dives, and narrative analysis.
* **Launch Readiness Invariant:** **The complete autonomous system with the 3D visual city is not promised or required to be fully deployed by the November 19, 2026 release date.** The engineering priority is to have the core headless pipeline (Phases 1–3) operational and verified, while full automation, social scaling, and the Babylon.js visual city mature progressively post-launch.

---

### 2. Core Operational Principles

Every architectural and operational decision must satisfy these thirteen non-negotiable principles:

| # | Principle | Operational Mandate |
|---|---|---|
| **P-01** | **Extreme Cost Discipline** | Minimize token burn and API fees. Track the exact USD cost down to the 4th decimal for every prompt, audio clip, and video render. |
| **P-02** | **Deterministic First** | Use deterministic code (regex, string manipulation, templates, heuristic scoring) for any repetitive or structural task. Never deploy an LLM where Python logic suffices. |
| **P-03** | **Single Central Backend** | One authoritative FastAPI backend controls state, scheduling, queues, and security. No fragmented, unmonitored scripts. |
| **P-04** | **Shared Versioned Skills** | Prompts and agent behaviors are version-controlled YAML/JSON schema artifacts (`skills/v{N}/*`) with strict input/output contracts, not ad-hoc system strings. |
| **P-05** | **Unified Knowledge Base** | A centralized, append-only SQLite storage layer maintains verified GTA VI lore, leaks, and official data via FTS5 full-text keyword search. Semantic vector search is deferred until topic complexity justifies the extra mechanism. |
| **P-06** | **Interchangeable AI Models** | Zero vendor lock-in. All LLM calls pass through an abstracted `AIModelRouter` capable of switching between Groq, Poe, OpenRouter, DeepSeek, and local models dynamically. |
| **P-07** | **Safe Worker Isolation** | Parallel tasks execute in isolated application-level filesystem sandboxes (`storage/workspaces/{job_id}/`). Shared assets are strictly read-only. |
| **P-08** | **Media Rights & Safe Assets** | No unverified fair-use loopholes (clip duration, zooms, overlays, or subtitles do NOT grant copyright immunity). All ingested B-roll and audio must be logged in a **Media Rights Registry** with verified rights basis. Prioritize original gameplay, licensed clips, and explicitly permitted material. |
| **P-09** | **Intelligent Deduplication** | Automated hash checks, URL fingerprinting, and normalized keyword overlap cache research findings and block duplicate generation (vector cosine similarity deferred). |
| **P-10** | **Granular Ledger Accounting** | Every task logs token counts, API execution latency, and financial costs to `cost_ledger`. Enforce reconciled budget caps: $0.50 target per video (assumption), $0.75 per-job cap, $1.50 daily cap (also clamped by remaining monthly budget), and $50.00 monthly cap. |
| **P-11** | **Fault Tolerance & Retries** | Network requests and external APIs enforce exponential backoff with jitter, strict timeouts, circuit breakers, and automatic fallbacks to backup providers. |
| **P-12** | **Human-in-the-Loop Gateway** | For the MVP, publishing requires explicit human sign-off via Telegram Bot with video previews and mandatory privacy selection (`unlisted`, `public`, `private`). Test uploads default to `unlisted`. |
| **P-13** | **Phased Visual Decoupling** | Lifecycle events are recorded in an SQLite Event Outbox table from Phase 1. Real-time streaming (SSE) and the Babylon.js 3D Agent City are scheduled strictly for Phase 5. The core pipeline must be 100% operationally sound before visual rendering begins. |

---

### 3. Core Departments & Functional Scope

The studio is organized into four distinct corporate entities:

```mermaid
graph TD
    subgraph Central Headquarters
        CHQ[Orchestrator & Controller]
        HIL[Human Approval Gateway - Telegram Bot]
        LEDGER[Financial & Token Ledger]
    end

    subgraph Research Corporation
        RC_INGEST[Connectors: Rockstar RSS, Reddit, YT API, Original Footage]
        RC_DEDUP[Deduplication & Hash Cache]
        RC_VERIFY[Fact Checker & Lore FTS5 Base]
        RC_SCORE[Viral Potential Scorer]
    end

    subgraph Production Corporation
        PC_ROUTER[Configurable AI Model Router]
        PC_SCRIPT[Scriptwriting & Pacing Engine]
        PC_AUDIO[TTS Voice Synthesis & SFX]
        PC_SUB[Whisper Subtitle Aligner]
        PC_RENDER[Remotion Video Compositor]
        PC_FFMPEG[FFmpeg Master Assembler]
    end

    subgraph Distribution & Analytics
        DA_PUB[Social Publisher: YT Data API & Manual TikTok]
        DA_METRIC[Telemetry & Retention Tracker]
        DA_RETENTION[Retention Analyzer & Feedback Loop]
    end

    CHQ -->|Dispatches Research Run| Research Corporation
    RC_SCORE -->|Qualified Topic Pitch| CHQ
    CHQ -->|Approves Production Job| Production Corporation
    Production Corporation -->|Delivers Master Draft| HIL
    HIL -->|Human Approved| Distribution & Analytics
    HIL -->|Rejected / Needs Revision| Production Corporation
    DA_METRIC -->|Performance Metrics| RC_SCORE
```

#### 3.1. Central Headquarters (CHQ)
* **Mission:** System governor, task dispatch, state coordination, and human-in-the-loop terminal.
* **Responsibilities:**
  - Enforces the **canonical job state machine**: `DRAFT_QUEUED`, `RESEARCHING`, `SCRIPTING`, `VOICING`, `RENDERING`, `PENDING_REVIEW`, `APPROVED`, `PUBLISHING`, `PUBLISHED`, `REVISION_REQUESTED`, `REJECTED`, `FAILED`, `RECOVERING`, `HOLD_BUDGET_EXCEEDED`.
  - Enforces task states: `PENDING`, `RUNNING`, `COMPLETED`, `FAILED`, `SKIPPED`.
  - Controls the human review gateway via Telegram Bot. Test uploads default to `unlisted`. Publishing requires explicit privacy selection (`unlisted`, `public`, `private`).
  - Enforces budget caps: Daily cap **$1.50** (strictly clamped by remaining monthly budget of $50.00), per-job hard cap **$0.75**, and per-video target **$0.50** (planning assumption).
  - Persists all state transitions and lifecycle events into an **SQLite Event Outbox table** from Phase 1. Real-time streaming transport (SSE) is deferred to Phase 5.

#### 3.2. Research Corporation (RC)
* **Mission:** Continuous discovery, deduplication, and trend synthesis across GTA VI community hubs.
* **Permitted MVP Sources:**
  - Official Rockstar Games Newswire RSS.
  - Permitted YouTube Data API metadata (`search.list` within 100 calls/day quota, `videos.list`, channel feeds). No website scraping; no User-Agent spoofing; no unauthorized caption scraping.
  - Permitted Reddit public sources (public RSS/JSON without block evasion).
  - User-owned original gameplay recordings ingested into the Media Rights Registry.
* **Staged & Deferred Connectors:**
  - Twitch and TikTok discovery connectors are staged behind formal API access and developer policy verification.
  - X (Twitter) and GTAForums connectors are deferred until compliant, cost-effective API access is secured.
* **Responsibilities:**
  - Cross-examines harvested claims against verified lore via SQLite FTS5 BM25 search (vector embeddings deferred).
  - Maintains the **Media Rights Registry** for all ingested media clips (`source_url`, `creator`, `timestamps`, `rights_basis`, `permission_evidence`, `allowed_platforms`, `expiry`). No fair-use assumptions based on short clip length, zooms, or overlays.
  - Formulates structured "Topic Pitches" ranked by viral potential and freshness.

#### 3.3. Production Corporation (PC)
* **Mission:** Programmatic translation of approved topic pitches into high-retention video files.
* **Responsibilities:**
  - Operates a **configurable AI Model Router** (with catalog fields: `provider`, `model_id`, `availability_status`, `tested_at`, `pricing_snapshot`, `fallback_priority`). No deprecated model IDs; verification required during Phase 3.
  - Enforces mathematically sound spoken pacing:
    - 45-second Short: $115–130$ words (~$2.6–2.8$ words/sec).
    - 50-second Short: $130–140$ words.
    - 58-second Short: $145–155$ words.
  - Synthesizes voiceovers via online EdgeTTS service for development, commercial ElevenLabs for premium narration, and Piper TTS for local offline fallback.
  - Aligns word-level timestamps using Whisper (`faster-whisper` local CPU/GPU).
  - Executes video rendering via Remotion:
    - **Remotion Licensing Rule:** Remotion's public pricing grants a **Free License** (including automation) to eligible individuals and small organizations of up to 3 people. "Remotion for Automators" applies to Company License users (>3 people) with a $100/mo minimum. Our small project does not assume a $100/mo fee without review; an eligibility check is conducted prior to production.
  - Performs final audio mixing, ducking, and -14 LUFS mastering via FFmpeg.

#### 3.4. Distribution & Analytics Corporation (DA)
* **Mission:** Controlled publishing, platform compliance, audience telemetry, and feedback loop closure.
* **Responsibilities:**
  - Prepares metadata (SEO titles, descriptions, hashtags, thumbnail selections).
  - Submits packages to human reviewers via Telegram Bot before transmission.
  - Governs YouTube Data API uploads according to current Google quota architecture:
    - Dedicated bucket: `videos.insert` (100 calls/day).
    - Dedicated bucket: `search.list` (100 calls/day).
    - Shared default pool: 10,000 units/day for all other API methods.
    - Supports direct uploads by unverified developer projects (per Google's November 2, 2026 reversal). Test uploads default to `unlisted`. Publishing requires explicit human privacy selection (`unlisted`, `public`, `private`).
  - Ingests 24-hour and 7-day retention curves, APV, and audience demographics (validating the initial US 18–34 hypothesis).
  - Feeds performance data back to Research Corporation to calibrate topic scoring algorithms.

---

### 4. Phased Development Roadmap

The project is structured into six strictly gated phases:

| Phase | Title | Focus & Core Milestones | Gating Condition to Proceed |
|---|---|---|---|
| **Phase 0** | **Architectural Blueprint** | Master plan, ADRs, task breakdown, AI routing design, testing specs, and risk registers. | Comprehensive architectural documents completed and verified. |
| **Phase 1** | **Core Engine & Deterministic Foundation** | FastAPI backend, SQLite WAL configuration, asynchronous task queue, application-level workspace isolation, Event Outbox persistence, and Telegram review gateway. | Task harness executes deterministic mock jobs end-to-end with Telegram approval. |
| **Phase 2** | **Research Corp & Knowledge Base** | Ingestion connectors (Rockstar RSS, Reddit, YT API metadata, original media intake), Media Rights Registry, FTS5 BM25 search (vectors deferred), fact verification. | RC autonomously identifies and ranks 10 valid GTA VI topic pitches with zero duplicate alerts. |
| **Phase 3** | **Production Pipeline & Rendering Engine** | Configurable AI Model Router, prompt skill library, TTS integration (online EdgeTTS / offline Piper), Whisper captioning, Remotion template benchmark & license check, FFmpeg post-processing. | System generates a complete, synced 45-second test video at projected unit cost in under 3 minutes. |
| **Phase 4** | **Distribution & Feedback Loop (MVP Release)** | YouTube Data API connector (100 upload calls/day quota model, unlisted default, explicit privacy choice), Telegram approval, telemetry scraping, cost ledger, 2 videos/day operational rhythm. | System runs for 7 consecutive days producing 2 approved videos/day within budget (<$1.50/day). |
| **Phase 5** | **Babylon.js 3D Agent City** | Server-Sent Events (SSE) real-time streaming endpoint, isometric 3D city scene, department buildings, worker avatars driven purely by live backend events from Event Outbox. | 3D visual scene loads in browser and accurately reflects real-time job processing without simulation drift. |

---

### 5. Production Targets & Operating Rhythm

* **Initial MVP Production Target:** 2 approved videos per day (operational target to be validated through an end-to-end benchmark encompassing editing, rendering, and quality control).
* **Target Audience Hypothesis:** US English-speaking gamers aged 18–34 (initial planning hypothesis, not verified audience analytics; subject to validation via Phase 4 telemetry).
* **Turnaround Speed:** Under 15 minutes from topic approval to ready-to-review master render.
* **Target Unit Cost Hypothesis:** $\le \$0.50$ per short video across all cost categories (operational target and unverified assumption until empirically measured).
* **Operating Budget Governance:**
  - Daily Budget Cap: **$1.50/day** (also strictly clamped by $\text{remaining monthly budget} = \$50.00 - \text{month\_spend\_to\_date}$).
  - Per-Job Hard Cap: **$0.75/job**.
  - Monthly Budget Cap: **$50.00/month**.

---

### 6. Cross-Document Reference Map

To navigate the complete Phase 0 Blueprint, refer to the following companion documents:

* [MASTER_PLAN.md](MASTER_PLAN.md) — *This document: Strategic scope, roadmap, and organizational architecture.*
* [ARCHITECTURE.md](ARCHITECTURE.md) — *Detailed system topology, data flows, database schema, workspace isolation, and video engine evaluation.*
* [TASKS.md](TASKS.md) — *Granular WBS with unique IDs, dependencies, acceptance criteria, test requirements, and cost drivers.*
* [AI_STRATEGY.md](AI_STRATEGY.md) — *Multi-model routing, prompt versioning format, Groq/Poe/DeepSeek tiering, and token minimization.*
* [COST_CONTROL.md](COST_CONTROL.md) — *Unit economics, ledger schema, rate limits, budget circuit breakers, and zero-cost local fallbacks.*
* [TESTING.md](TESTING.md) — *Testing pyramid, mock providers, deterministic regression tests, and automated QA gates.*
* [DECISIONS.md](DECISIONS.md) — *Architectural Decision Records (ADRs) justifying technical selections and tradeoffs.*
* [AGENTS.md](AGENTS.md) — *Agent personas, department assignments, state machines, tool access boundaries, and 3D event bindings.*
* [RISKS_AND_ASSUMPTIONS.md](RISKS_AND_ASSUMPTIONS.md) — *Risk register, TBD assumptions log, mitigation plans, and disaster recovery strategies.*
