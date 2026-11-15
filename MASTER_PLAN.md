# GTA VI Content Factory & AI Agent City
## Master Plan & Strategic Roadmap (Phase 0 Blueprint)

---

### 1. Executive Summary & Vision

The **GTA VI Content Factory & AI Agent City** is an autonomous, cost-engineered digital media studio purpose-built to research, produce, review, and distribute high-engagement GTA VI video content with audience demographics treated as an unverified hypothesis.

The project operates under a strict dual-reality design:
1. **The Backend Engine (Content Factory):** A deterministic, highly auditable Python/FastAPI backend backed by SQLite (WAL mode), utilizing a bounded asynchronous dispatcher and worker lifecycle, application-level isolated workspaces, a single-provider AI adapter with a configurable model catalog, and one selected STT path, one verified TTS path, and FFmpeg with simple reusable templates as its only MVP renderer.
2. **The Visual Interface (3D Agent City - Phase 5):** A real-time, browser-based 3D isometric city built with Babylon.js. Buildings represent operational departments, and animated 3D characters represent autonomous agents. Crucially, **the 3D visualization is an event-driven view layer reflecting genuine backend transactions and state changes—it never performs decorative, fake, or ungrounded animations.** Real-time streaming (via Server-Sent Events) is deferred to Phase 5, while lifecycle events are durably persisted in an SQLite Event Outbox table from Phase 1.

The initial benchmark is at least two quality videos per day, an empirical target only. It is neither guaranteed nor a phase gate. Report throughput and quality as measured evidence.

**Both Shorts and Long-form are first-class MVP outputs.** Each job pins a versioned `shorts_v1` (9:16) or `longform_v1` (16:9) profile. An approved `ResearchPackage` and human-approved multi-deliverable `ContentPlan` can produce one Long-form video and multiple distinct Shorts, sharing evidence and actual research cost without duplicate research. Their scripts, captions, render profiles, QC, metadata, thumbnail requirements and cost measurements remain format-specific. Duration targets are configurable/TBD and distinct from platform eligibility.

**Commercial production and publishing approval is withheld** until the critical commercial-use rights basis for intended monetized GTA VI material is documented and reviewed. Phase 0 approves the technical architecture only and permits restricted engineering with synthetic/mock data; it grants no copyright, licence or commercial permission. Until resolved, the blocker prevents rendering Rockstar or commercially uncleared assets, commercial GTA VI production and live publishing of GTA VI material. User-owned gameplay recordings do not automatically grant commercial rights.

#### 1.1. GTA VI Release Timeline & Phased Content Strategy
Rockstar Games has officially established the GTA VI release date as **November 19, 2026**. Content production is phased strategically around this milestone:
* **Pre-Launch Strategy (Months leading up to Nov 19, 2026):** Focus on verified official Trailer breakdowns, official announcement analysis and evidence-linked lore; use manually supplied Rockstar Newswire URLs, and do not imply permission to commercially reuse Rockstar assets using the FTS5 Knowledge Base.
* **Launch-Week Strategy (Nov 19 – Nov 26, 2026):** Rapid-fire coverage of official launch announcements, Day-1 feature highlights, performance settings, and verified Easter eggs.
* **Post-Launch Workflow:** Intake and cataloging of original gameplay recordings into reusable asset records, subject to a documented rights basis covering the specific commercial use and platform. Recording ownership alone does not establish rights to underlying Rockstar IP.
* **Launch Readiness Invariant:** **The complete autonomous system with the 3D visual city is not promised or required to be fully deployed by the November 19, 2026 release date.** The engineering priority is to have the core headless pipeline (Phases 1–3) operational and verified, while full automation, social scaling, and the Babylon.js visual city mature progressively post-launch.

---

### 2. Core Operational Principles

Every architectural and operational decision must satisfy these thirteen non-negotiable principles:

| # | Principle | Operational Mandate |
|---|---|---|
| **P-01** | **Extreme Cost Discipline** | Minimize token burn and API fees. Track runtime production costs as integer micro-dollars for every paid request and disclose shared costs; developer subscriptions are separate all-in costs. |
| **P-02** | **Deterministic First** | Use deterministic code (regex, string manipulation, templates, heuristic scoring) for any repetitive or structural task. Never deploy an LLM where Python logic suffices. |
| **P-03** | **Single Central Backend** | One authoritative FastAPI backend controls state, scheduling, queues, and security. No fragmented, unmonitored scripts. |
| **P-04** | **Shared Versioned Skills** | Prompts and agent behaviors are version-controlled YAML/JSON schema artifacts (`skills/v{N}/*`) with strict input/output contracts, not ad-hoc system strings. |
| **P-05** | **Unified Knowledge Base** | A centralized, append-only SQLite storage layer maintains verified GTA VI lore, leaks, and official data via FTS5 full-text keyword search. Semantic vector search is deferred until topic complexity justifies the extra mechanism. |
| **P-06** | **Replaceable AI Integration** | MVP uses one configured provider behind a small adapter; model and price are verified in a configurable catalog. Other providers are deferred. |
| **P-07** | **Safe Worker Isolation** | Parallel tasks execute in isolated application-level filesystem sandboxes (`storage/workspaces/{job_id}/`). Shared assets are strictly read-only. |
| **P-08** | **Media Rights & Safe Assets** | No unverified fair-use loopholes (clip duration, zooms, overlays, or subtitles do NOT grant copyright immunity). All ingested B-roll and audio must be logged in a **Media Rights Registry** with verified rights basis. Prioritize original gameplay, licensed clips, and explicitly permitted material. |
| **P-09** | **Intelligent Deduplication** | Automated hash checks, URL fingerprinting, and normalized keyword overlap cache research findings and block duplicate generation (vector cosine similarity deferred). |
| **P-10** | **Granular Ledger Accounting** | Ledger actuals/reservations by format, stage, ResearchPackage and deliverable. Shorts target $0.50 empirically and proposed cap $0.75/job; Long-form cap is a finite configured TBD until benchmark. Both share $1.50 rolling-24-hour and $50/month limits. |
| **P-11** | **Bounded Fault Handling** | Requests use strict timeouts and bounded retries; budget circuit breakers block new paid work. Provider failover is deferred. |
| **P-12** | **Human-in-the-Loop Gateway** | For the MVP, publishing requires explicit human sign-off via Telegram Bot with video previews and mandatory privacy selection (`unlisted`, `public`, `private`). Test uploads default to `unlisted`. |
| **P-13** | **Phased Visual Decoupling** | Lifecycle events are recorded in an SQLite Event Outbox table from Phase 1. Real-time streaming (SSE) and the Babylon.js 3D Agent City are scheduled strictly for Phase 5. The core pipeline must be 100% operationally sound before visual rendering begins. |

---

### 3. Core Departments & Functional Scope

The studio is organized into four distinct functional departments:

```mermaid
graph TD
    subgraph Central Headquarters
        CHQ[Orchestrator & Controller]
        HIL[Human Approval Gateway - Telegram Bot]
        LEDGER[Financial & Token Ledger]
    end

    subgraph Research Corporation
        RC_INGEST[One YouTube Atom feed (validate) + manual URL intake]
        RC_DEDUP[Deduplication & Hash Cache]
        RC_VERIFY[Fact Checker & Lore FTS5 Base]
        RC_SCORE[Viral Potential Scorer]
    end

    subgraph Production Corporation
        PC_ROUTER[Configurable AI Model Router]
        PC_SCRIPT[Scriptwriting & Pacing Engine]
        PC_AUDIO[TTS Voice Synthesis & SFX]
        PC_SUB[One selected STT / aligner]
        PC_RENDER[FFmpeg Template Renderer]
        PC_FFMPEG[FFmpeg Master Assembler]
    end

    subgraph Distribution & Analytics
        DA_PUB[YouTube-first Publisher]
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
  - Enforces the **canonical job state machine**: See the authoritative Job state register in [ARCHITECTURE.md](ARCHITECTURE.md): includes `PUBLISH_VERIFICATION_REQUIRED` and terminal `CANCELLED`.
  - Enforces task states: `PENDING`, `RUNNING`, `COMPLETED`, `FAILED`, `SKIPPED`, `CANCELLED`.
  - Controls the human review gateway via Telegram Bot. A review approval records the explicit privacy selection (`unlisted`, `public`, `private`) and ends in `APPROVED`; publishing begins separately in Phase 4.
  - Enforces format-aware finite per-job caps, including outstanding reservations; Shorts cap is proposed at **$0.75** and target **$0.50** empirically. Long-form cap is finite and configured before work (value TBD after benchmark). Both share **$1.50 rolling-24-hour** and **$50 calendar-month** production caps.
  - Persists all state transitions and lifecycle events into an **SQLite Event Outbox table** from Phase 1. Real-time streaming transport (SSE) is deferred to Phase 5.

#### 3.2. Research Corporation (RC)
* **Mission:** Compliant topic intake, deduplication, evidence research and ContentPlan preparation from authorized sources; source coverage is not represented as broad community trend measurement until implemented.
* **Permitted MVP Sources:**
  - One official YouTube channel Atom feed as the first connector (validate endpoint behavior); manually supplied Rockstar Newswire URLs.
  - Permitted YouTube Data API metadata may be used only after current quota and OAuth review; no scraping or third-party caption downloading.
  - Gameplay recordings ingested as reusable assets only after asset-level rights review; user recording does not itself confer commercial rights to game IP.
* **Staged & Deferred Connectors:**
  - Reddit (OAuth and any required commercial agreement), Twitch, TikTok, Instagram, X, and GTAForums are deferred until compliant access is verified.
* **Responsibilities:**
  - Cross-examines harvested claims against verified lore via SQLite FTS5 BM25 search (vector embeddings deferred).
  - Maintains reusable asset-level rights records and per-deliverable asset usage. No fair-use assumptions based on short clip length, zooms, or overlays.
  - Formulates versioned `ResearchPackage` evidence and a human-approved multi-deliverable `ContentPlan`.

#### 3.3. Production Corporation (PC)
* **Mission:** Programmatic production of both Shorts and Long-form from approved research and ContentPlans.
* **Responsibilities:**
  - Uses one provider through a **configurable model catalog** (fields include provider, model ID, availability, verification date, pricing source/date). All values remain TBD until verified; unknown prices block paid calls.
  - Uses versioned `shorts_v1` and `longform_v1` profiles with configurable editorial pacing and duration; numeric targets are **TBD** until review and host measurement.
  - Uses one selected TTS path; alternatives are deferred until operational need and terms/cost are verified.
  - Uses one selected STT path; accuracy, word-level timing, privacy, cost and runtime are measured before selection.
  - Uses FFmpeg with simple reusable templates as the only MVP renderer; advanced motion engines are deferred:
    - Verify the exact FFmpeg binary configuration and linked components; licensing obligations depend on the build.
  - Builds canonical script-derived ASS captions using STT timing/pronunciation checks; renders both formats through FFmpeg; runs QC before human review. Long-form uses chapter/segment checkpoints and fair render scheduling.

#### 3.4. Distribution & Analytics Corporation (DA)
* **Mission:** Controlled publishing, platform compliance, audience telemetry, and feedback loop closure.
* **Responsibilities:**
  - Prepares format-specific title, description, tags/category, disclosure fields, chapters, and generated/reviewed thumbnails before human production review.
  - Submits packages to human reviewers via Telegram Bot before transmission. Approval ends at `APPROVED`; Phase 4 alone starts publishing and enters `PUBLISHING`.
  - Uses YouTube-first publishing. Current OAuth, project verification, quota, and privacy behavior must be verified from official documentation before live uploads; until then publishing remains dry-run/manual. Explicit human approval and privacy choice are mandatory.
  - Analytics ingestion and feedback are optional post-MVP work; latency and access are not assumed and do not gate the production/cost trial.

---

### 4. Phased Development Roadmap

The project is structured into six strictly gated phases:

| Phase | Title | Focus & Core Milestones | Gating Condition to Proceed |
|---|---|---|---|
| **Phase 0** | **Architectural Blueprint** | Blueprint docs, ownership, dependency graph, and assumptions. | `TSK-P0-GATE-02`: all docs present; IDs unique; dependencies resolve; graph acyclic; gates measurable. |
| **Phase 1** | **Core Engine & Deterministic Foundation** | SQLite state, durable dispatcher, format-aware budget reservations, Windows host qualification/recovery and checkpoints. | `TSK-P1-GATE-08`: durable queue, bounded recovery, Windows host evidence and budget reservations pass; approval does not publish. |
| **Phase 2** | **Research & Knowledge Base** | Compliant connectors, FTS5, dedup, verified versioned ResearchPackages, asset rights, valid multi-deliverable ContentPlans. | `TSK-P2-GATE-07`: evidence-backed packages and claims, rights checks, valid pitches and human-approved ContentPlans pass. |
| **Phase 3** | **Shorts and Long-form Production** | Both format profiles; scripts, TTS/alignment, ASS captions, assets, segmented Long-form, FFmpeg rendering, thumbnails/metadata, QC. | `TSK-P3-GATE-08`: one QC-passing Short AND one QC-passing Long-form fixture, with Windows resource and recovery evidence. |
| **Phase 4** | **YouTube-First Distribution & Operational Trial** | Human approval, rights-eligible idempotent publishing, thumbnail verification, seven-day production/cost trial. | `TSK-P4-GATE-06`: reconciled ledger and trial evidence within shared and format caps; analytics is not a dependency. |
| **Phase 5** | **Babylon.js Agent City (Deferred)** | SSE, city scene, event-bound avatars. | `TSK-P5-GATE-04`: backend transitions demonstrably map to client states; idle backend yields no active avatar movement. |

---

### 5. Production Targets & Operating Rhythm

* **Initial MVP Production Target:** 2 approved videos per day (operational target to be validated through an end-to-end benchmark encompassing editing, rendering, and quality control).
* **Target Audience Hypothesis:** US English-speaking gamers aged 18–34 (initial planning hypothesis, not verified audience analytics; subject to validation via Phase 4 telemetry).
* **Turnaround Speed:** Measure topic-to-review time during Phase 3/4 on the named Windows host; no time guarantee is set before benchmarking.
* **Target Unit Cost Hypothesis:** $0.50 per completed Short is an empirical target; Shorts have a proposed $0.75/job cap. Long-form cap remains TBD after benchmarking but must be finite before paid calls. All formats share $1.50 rolling-24-hour and $50 calendar-month limits in `COST_CONTROL.md`.
* **Operating Budget Governance:**
  - Daily Budget Cap: **$1.50/day** (also strictly clamped by $\text{remaining monthly budget} = \$50.00 - \text{month\_spend\_to\_date}$).
  - Shorts per-job cap: **$0.75/job proposed**; Long-form: finite cap required, value TBD pending benchmark.
  - Monthly Budget Cap: **$50.00/month**.

---

### 6. Cross-Document Reference Map

To navigate the complete Phase 0 Blueprint, refer to the following companion documents:

* [MASTER_PLAN.md](MASTER_PLAN.md) — *This document: Strategic scope, roadmap, and organizational architecture.*
* [ARCHITECTURE.md](ARCHITECTURE.md) — *Detailed system topology, data flows, database schema, workspace isolation, and video engine evaluation.*
* [TASKS.md](TASKS.md) — *Granular WBS with unique IDs, dependencies, acceptance criteria, test requirements, and cost drivers.*
* [AI_STRATEGY.md](AI_STRATEGY.md) — *Single-provider MVP adapter, configurable model catalog, and versioned skills.*
* [COST_CONTROL.md](COST_CONTROL.md) — *Ledger, reservations, settlement, reconciled budget caps, and circuit breakers.*
* [TESTING.md](TESTING.md) — *Testing pyramid, mock providers, deterministic regression tests, and automated QA gates.*
* [DECISIONS.md](DECISIONS.md) — *Architectural Decision Records (ADRs) justifying technical selections and tradeoffs.*
* [AGENTS.md](AGENTS.md) — *Agent personas, department assignments, state machines, tool access boundaries, and 3D event bindings.*
* [RISKS_AND_ASSUMPTIONS.md](RISKS_AND_ASSUMPTIONS.md) — *Risk register, TBD assumptions log, mitigation plans, and disaster recovery strategies.*


### 7. Reconciliation baseline

Development assistants (Codex, Claude Code, Gemini, and Antigravity if available) may work independently on development tasks. Their subscriptions are development spend and do not supply production credentials. Runtime MVP uses one provider and one model through the shared router, no automatic provider fallback.

MVP stack: Python 3.11+, FastAPI, SQLite/SQLAlchemy, asyncio dispatcher/workers, one configured runtime AI provider/model, one selected TTS, one selected STT, FFmpeg with required fonts/libass, deterministic Pillow graphics, Telegram Bot API, YouTube Data API, Git, and Markdown skills/contracts. PostgreSQL, Redis, Make.com orchestration, Poe, extra providers, additional social connectors, vector DB, Kubernetes and Babylon.js remain optional or deferred. FFmpeg is the sole MVP renderer.

Every phase has entry/exit criteria in `TASKS.md`. Phase 1 requires dispatcher, durable queue, Windows host qualification, budget reservations and recovery. Phase 2 requires versioned traceable ResearchPackages, eligible assets and human-approved ContentPlans. Phase 3 requires one QC-passing Short and Long-form fixture plus measured Windows benchmarks. Phase 4 requires human-approved safe publishing and verified video/thumbnail outcomes; the seven-day cost/stability trial excludes delayed analytics. Phase 5 waits until the pipeline is functional and validates city states against backend events.

The Rockstar release date is officially November 19, 2026 (checked 2026-11-15); launch timing is context, not a delivery promise. See `RISKS_AND_ASSUMPTIONS.md` external fact register for dated sources and consequences.
