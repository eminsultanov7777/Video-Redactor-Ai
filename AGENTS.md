# Agent Responsibilities & City Protocol
## GTA VI Content Factory & AI Agent City

### 1. Runtime model

An Agent is a bounded software role executed by shared workers, not a dedicated model or autonomous process per character. Development tools (Codex, Claude Code, Gemini, Antigravity if available) assist with code, documentation and review; they are not runtime API credentials. Production workers share the configured single-provider `AIModelRouter`, versioned Skills, Pydantic contracts, SQLite database, Event Outbox and Budget Governor.

The MVP has four departments: Central Headquarters, Research Corporation, Production Corporation, and Distribution & Analytics. Roles below retain stable event/visualization identifiers for compatibility; identifiers describe responsibilities, not dedicated models or processes. A worker may execute several roles/Skills.

```mermaid
graph TD
  GOV[Central HQ: Governor / Dispatcher] --> RES[Research: intake / verify / pitch]
  RES --> PROD[Production: script / audio / render]
  PROD --> REVIEW[Central HQ: Human Review Gate]
  REVIEW -->|APPROVED| PUB[Distribution: Publisher]
  PUB --> ANA[Analytics: deferred feedback]
  ANA -. later, evidence-backed .-> RES
```

### 2. Role contracts

| Role ID | Role | Department | Responsibility and permitted actions |
|---|---|---|
| `chq_governor` | Governor / Dispatcher | Central HQ | Claims ready jobs safely; checks dependencies, capacity, budgets, state-version and plan/package eligibility (admits jobs only from an `APPROVED` ContentPlan with a fresh `APPROVED` ResearchPackage); owns recovery and backup coordination; never publishes on behalf of a human. |
| `chq_review_gate` | Review Gate | Central HQ | Delivers QC artifacts and handles authorized Telegram callbacks. Approval records explicit privacy and ends at `APPROVED`. Revision records the requested revision type and requeues only its earliest affected stage; rejection is terminal. |
| `rc_trend_scout` | Research Intake | Research | Uses one validated YouTube channel Atom feed, gated permitted metadata, manually supplied Newswire URLs, and user-owned/explicitly licensed source records. No scraping, endpoint evasion, unauthorized captions or unapproved Reddit RSS. Creates versioned source snapshots/hashes subject to source terms. |
| `rc_lore_verifier` | Claim Verifier | Research | Stores atomic claims with many-to-many source evidence and locators; labels verified, speculation, contradicted/debunked or unresolved; unresolved critical claims block a ContentPlan. LLM assistance cannot promote a claim without evidence. |
| `rc_topic_pitcher` | Topic Pitcher | Research | Creates a ResearchPackage and candidate ContentPlan with independent Shorts/Long-form angles. Human approval is required before fan-out; package research cost is charged once. Packages and plans follow the `DRAFT`/`APPROVED`/`STALE`/`SUPERSEDED`/`REVOKED` register in [ARCHITECTURE.md](ARCHITECTURE.md) §2.4. |
| `pc_script_director` | Script / Production Worker | Production | Runs the versioned Short or dedicated Long-form Skill through the configured model; validates profile pacing/schema and claim IDs, and maps scenes to rights-eligible assets or approved no-media fallback. |
| `pc_voice_engineer` | Audio Worker | Production | Uses the single selected TTS and STT/aligner. TTS must pass rights/price and voice-quality gate; local STT requires Windows benchmark. STT supplies timing/pronunciation checks, never canonical caption text. |
| `pc_visual_compositor` / `pc_audio_master` | Video / Audio Worker | Production | Uses FFmpeg only for MVP with profile-driven layouts, ASS captions, asset timelines, segment checkpoints, and deterministic graphics where practical. QC produces `qc_report.json`; only a pass reaches `PENDING_REVIEW`. |
| `da_publisher` | Publisher | Distribution | Starts only from committed `APPROVED`, after QC, human approval and explicit privacy. Before any upload bytes, re-checks plan/package eligibility and every used asset's rights, expiry, platform and commercial-use clearance; any failure moves the job to `HOLD_ELIGIBILITY_REVIEW` for human review without uploading. Uses resumable upload and marker reconciliation; ambiguous result becomes `PUBLISH_VERIFICATION_REQUIRED`; never blindly retries. |
| `da_telemetry_analyst` | Analyst | Distribution & Analytics | Optional/deferred. Collects authorized metrics when available; no analytics delay blocks the Phase 4 cost/stability gate. |

### 3. Event/state truth and security

Job and Task state meanings, ownership, transitions and recovery are authoritative in [ARCHITECTURE.md](ARCHITECTURE.md). Each state transition is a compare-and-set with `state_version`, written in a serialized transaction together with its immutable Event Outbox record. Per-job exceptions are contained; they cannot cancel unrelated workers or Telegram polling.

All Telegram updates, including callbacks, are authorized against `ADMIN_TELEGRAM_USER_ID`. Duplicate, stale or racing callbacks are no-ops answered as already processed. `PUBLISHED` requires verified remote status and URL. `REJECTED` and `CANCELLED` never return silently to the queue.

Reusable `media_assets` record source/creator, rights basis, permission evidence, allowed platforms, commercial-use status, expiry/restrictions, reviewer and review timestamp; `asset_usage` records each deliverable/timeline use. Recording ownership does not itself establish commercial rights to underlying Rockstar IP. Rights uncertainty sets `RIGHTS_REVIEW_REQUIRED` and blocks rendering/publishing. Review cards include script, preview, QC report, cost, metadata, chapters where relevant, and thumbnail candidate before explicit human approval.

### 4. City visualization (Phase 5 only)

Babylon.js and SSE are deferred until the content pipeline works. Departments/buildings may be visualized, but no permanent AI model is assigned to a desk. Every avatar animation or movement must correspond to a committed backend state/event; idle backend means idle avatars. `RECOVERING` and `RECONCILING_UPLOAD` visuals appear only while those operations are actually running.

| Backend state/event | City presentation | Location |
|---|---|---|
| `IDLE` | Seated, idle posture | Assigned department building |
| `RESEARCHING` | Inspecting verified data | Research terminal |
| `SCRIPTING` | Typing | Production studio |
| `CAPTIONING` / `ASSET_SELECTION` | Preparing script-derived captions / building rights-checked timeline | Production studio |
| `RENDERING` | Working at render bay; indicators reflect actual task state | Production render bay |
| `QC` | Checking measured output and report | Production review station |
| `METADATA` | Preparing metadata and thumbnail candidate for review or targeted revision | Production studio |
| `PENDING_REVIEW` | Waiting at review table | Central HQ |
| Committed department transition | Walk along outdoor route only after job state transition commits | Outdoor plaza between departments |
| `EMERGENCY_HALT` | Red warning beacon and stationary avatar | Central HQ |
| `RECOVERING` / upload reconciliation | Clipboard/checking only while recovery/reconciliation is active | Relevant building entrance |
| `PUBLISH_VERIFICATION_REQUIRED` | Amber question marker while human verification is pending | Central HQ |

No job activity means all avatars remain idle. Event payloads are sourced from the Phase 1 SQLite outbox; SSE and Babylon.js are Phase 5 work.
