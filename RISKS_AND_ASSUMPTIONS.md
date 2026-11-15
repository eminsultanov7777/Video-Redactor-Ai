# Risk Register, Assumptions Log & Disaster Recovery
## GTA VI Content Factory & AI Agent City

---

### 1. Risk Register & Mitigation Matrix

The risk profile of the GTA VI Content Factory spans technical, legal, economic, and operational domains. Every risk is categorized by Likelihood (L: 1–5), Impact (I: 1–5), Risk Score ($R = L \times I$), and associated mitigation runbook.

```mermaid
quadrantChart
    title Risk Priority Matrix
    x-axis Low Likelihood --> High Likelihood
    y-axis Low Impact --> High Impact
    quadrant-1 High Priority / Urgent
    quadrant-2 Monitor Closely
    quadrant-3 Low Concern
    quadrant-4 Tactical Mitigation
    "Take-Two Copyright Strikes": [0.65, 0.95]
    "Remotion Memory Saturation": [0.70, 0.75]
    "EdgeTTS Service Revocation": [0.55, 0.60]
    "LLM Token Cost Overrun": [0.40, 0.50]
    "SQLite Lock Contention": [0.30, 0.40]
    "YouTube Shadowban / Reused Content": [0.60, 0.85]
    "Telegram Bot Delivery Delay": [0.25, 0.35]
```

#### Detailed Risk Specifications

| Risk ID | Category | Description | L | I | Score | Prevention & Mitigation Strategy |
|---|---|---|---|---|---|---|
| **RSK-LEG-01** | **Legal** | **Take-Two Interactive Copyright Claims / Fair Use Rejection.** Rockstar/Take-Two issues Content ID or manual copyright strikes on footage. | 4 | 5 | **20** | **Media Rights Registry & Permission Governance:** Do not rely on simplistic rules-of-thumb (e.g. clips $<4\text{s}$, zooms, or subtitle overlays do *not* automatically grant legal safe harbor). Maintain a strict `media_rights_registry` verifying `source_url`, `creator`, `rights_basis`, and `permission_evidence`. Prioritize official Rockstar press assets, user-owned recorded gameplay, and community footage with explicit written consent; immediately quarantine disputed assets. |
| **RSK-PLT-02** | **Platform** | **YouTube / TikTok "Reused Content" Flag.** Algorithmic demonetization or shadowbanning due to synthetic voiceover and automated editing patterns. | 3 | 5 | **15** | **Human Review & Organic Audio Mix:** Enforce mandatory human-in-the-loop sign-off; vary script structures, pacing, and hooks; blend background game SFX and subtle music ducking to create a broadcast-quality composite that avoids repetitive templated audio signatures. |
| **RSK-SYS-03** | **Technical** | **Host Memory Saturation during Remotion Render.** Headless Chromium crashes host machine with Out-Of-Memory (OOM) error during video compilation. | 4 | 4 | **16** | **Strict Concurrency Clamping:** Enforce a hard semaphore limiting Remotion render workers to $N=1$; set Node.js `--max-old-space-size=2048`; configure automatic process termination if memory exceeds 80%. |
| **RSK-API-04** | **Technical** | **EdgeTTS Online Service Endpoint Discontinuation.** Microsoft alters or authenticates the undocumented online EdgeTTS service endpoint, breaking free speech synthesis. | 3 | 3 | **9** | **Online vs. Local Offline Fallbacks:** Note that EdgeTTS is an **online service**, not local. The abstracted `ITTSEngine` allows instantaneous failover to genuinely local offline Piper TTS ($0.00) or commercial cloud OpenAI TTS / ElevenLabs via a configuration flag (`TTS_PROVIDER=piper`). |
| **RSK-FIN-05** | **Economic** | **Runaway API Token Consumption.** Prompt loop or parsing bug repeatedly triggers Tier 2/3 LLMs, draining budget. | 2 | 4 | **8** | **Autonomous Circuit Breakers:** Hard daily spend cap (\$1.50/day, clamped dynamically by the remaining \$50.00 monthly budget) in SQLite `cost_ledger`; per-job hard cap (\$0.75); automatic process termination on 3 consecutive validation failures, transitioning job to `HOLD_BUDGET_EXCEEDED`. |
| **RSK-DAT-06** | **Technical** | **SQLite Single-Writer Lock Contention & Same-Host Limit.** High-frequency writes cause contention; attempts to access WAL across network filesystems cause corruption. | 2 | 3 | **6** | **Serialized Single Writer & Same-Host Enforcement:** SQLite WAL permits concurrent readers but strictly **one writer at a time** and requires **same-host local execution** (no NFS/SMB). Busy timeout is set to 10000ms. Startup recovery sweep restores interrupted jobs after restarts (`asyncio.TaskGroup` manages coroutines, not durable state). |
| **RSK-OPS-07** | **Operational**| **Reviewer Latency & Pipeline Stoppage.** Human administrator fails to review Telegram approval cards in time, stalling the 2 videos/day rhythm. | 3 | 2 | **6** | **Configurable Review Window & Queue Buffering:** System continues researching and staging finished drafts up to a buffer limit of 5 completed videos; sends automated reminder pings after 2 hours. |
| **RSK-API-08** | **Platform** | **YouTube Data API Daily Quota Exhaustion.** Uploading videos exceeds daily API quota allotments. | 2 | 3 | **6** | **Quota Governance & Unverified Upload Policy:** Google provides dedicated quota buckets: 100 calls/day specifically for `videos.insert` and 100 calls/day for `search.list`, while other endpoints consume the default 10,000 units/day pool. The outdated 1,600-units-per-upload metric is obsolete. Unverified projects are permitted to upload directly following Google's November 2, 2026 policy reversal. System defaults test uploads to `unlisted`, requires explicit human privacy selection via Telegram (`APPROVE_PUBLIC` vs `APPROVE_UNLISTED`), and throttles uploads to target 2–4/day. |
| **RSK-LEG-09** | **Legal / Commercial** | **Remotion Commercial / Automator Licensing Ambiguity.** Commercial licensing compliance uncertainty regarding headless automated video rendering. | 2 | 3 | **6** | **Formal Licensing Verification:** Remotion's public licensing terms state that eligible individuals and small organizations of up to 3 people may use the Free License, explicitly permitting automation. The "Remotion for Automators" tier ($100/mo minimum) applies exclusively to Company License users (>3 people). Validate eligibility during Phase 3 ([DECISIONS.md](DECISIONS.md#adr-003)); do not assume small-scale automation automatically incurs $100/month fees. |

---

### 2. Unverified Assumptions Log (TBD Register)

All preliminary hypotheses that require empirical verification during implementation are logged below with explicit **[TBD]** markers and verification milestones:

| Assumption ID | Hypothesis / Architectural Premise | Status | Verification Milestone | Target Phase |
|---|---|---|---|---|
| **ASM-01** | **[TBD]** Remotion rendering on the host machine will render a 45-second 1080x1920 60fps video in under 90 seconds without dropping below 30 FPS. | **TBD** | Benchmark script in `renderers/remotion/benchmark.ts` | Phase 3 (`TSK-P3-VID-04`) |
| **ASM-02** | **[TBD]** Microsoft EdgeTTS online neural voices maintain acceptable audience retention on YouTube Shorts compared to ElevenLabs. | **TBD** | A/B test 10 videos (5 EdgeTTS vs 5 ElevenLabs) tracking 24h retention | Phase 4 (`TSK-P4-ANL-02`) |
| **ASM-03** | **[TBD]** Local `faster-whisper` running the `base.en` model can achieve word-level timestamp precision within $\pm 50\text{ ms}$ on host hardware. | **TBD** | Ground-truth audio alignment test in `tests/test_whisper.py` | Phase 3 (`TSK-P3-AUD-03`) |
| **ASM-04** | **[TBD]** SQLite WAL mode will handle concurrent reads with serialized single-writer transactions without `SQLITE_BUSY` errors on the same host. | **TBD** | Concurrency stress test in `tests/test_db_wal.py` | Phase 1 (`TSK-P1-DB-02`) |
| **ASM-05** | **[TBD]** Primary Tier 2 LLM in the configurable Model Catalog ([AI_STRATEGY.md](AI_STRATEGY.md#1-three-tier-ai-routing-strategy)) will achieve $\ge 95\%$ first-pass Pydantic JSON schema adherence on script generation skills. | **TBD** | 50-run offline evaluation benchmark in `tests/eval_skills.py` | Phase 3 (`TSK-P3-RTR-01`) |
| **ASM-06** | **[TBD]** Telegram Bot API can reliably deliver 15–30MB preview MP4 files to mobile clients in under 10 seconds without throttling. | **TBD** | Telemetry upload test in `tests/test_telegram_upload.py` | Phase 1 (`TSK-P1-TG-04`) |
| **ASM-07** | **[TBD]** Permitted RSS feeds (Rockstar Newswire, Reddit r/GTA6) provide sufficient latency and uptime without requiring paid scraping or unauthorized endpoints. | **TBD** | 48-hour continuous ingestion monitor | Phase 2 (`TSK-P2-SCR-02`) |
| **ASM-08** | **[TBD]** Production Target Validation: The production goal of $\ge 2$ videos per day is sustainable end-to-end including editing, rendering, and QC. | **TBD** | 7-day end-to-end trial run producing 14 approved videos | Phase 4 (`TSK-P4-OPS-03`) |
| **ASM-09** | **[TBD]** Unit Cost Target Assumption: Runtime per-video unit cost remains $\le \$0.50$ across Categories C1–C6 (with Category C7 developer tools tracked separately under the \$50.00 monthly cap). | **TBD** | Full cost ledger empirical audit in Phase 4 trial | Phase 4 (`TSK-P4-OPS-03`) |
| **ASM-10** | **[TBD]** Audience Demographic Hypothesis: US English-speaking gamers aged 18–34 represent the primary retention demographic for generated content. | **TBD** | First 30 days YouTube Analytics demographic telemetry | Phase 4 (`TSK-P4-ANL-02`) |
| **ASM-11** | **[TBD]** Remotion Licensing Applicability: Internal automated pipeline qualifies under the Free License for eligible small entities ($\le 3$ people) rather than requiring the Company "Remotion for Automators" tier (\$100/mo minimum). | **TBD** | Legal terms review and team size validation ([DECISIONS.md](DECISIONS.md#adr-003)) | Phase 3 (`TSK-P3-VID-04`) |

---

### 3. Disaster Recovery & Rollback Runbooks

#### 3.1. Database Corruption or Lockout Recovery
* **Trigger:** SQLite file reports corruption or persistent `SQLITE_CORRUPT` error.
* **Runbook:**
  1. Terminate all backend worker processes immediately (`taskkill /F /IM python.exe`).
  2. Verify if the database can be recovered from the WAL file:
     ```bash
     sqlite3 data/factory.db ".recover" | sqlite3 data/factory_recovered.db
     ```
  3. If recovery fails, restore the most recent daily snapshot from `data/backups/factory_YYYYMMDD.db`.
  4. Run Alembic verification to ensure schema integrity:
     ```bash
     alembic check
     ```
  5. Restart the backend service (startup recovery reconciles orphaned tasks to `FAILED` and active jobs to `RECOVERING`).

#### 3.2. Catastrophic Third-Party API Outage (LLM / TTS)
* **Trigger:** Primary model provider in `config/model_catalog.yaml` suffers global downtime (>10 minutes).
* **Runbook:**
  1. The `AIModelRouter` circuit breaker automatically detects 3 consecutive failed calls and routes traffic to the catalog fallback priority (e.g. secondary cloud provider).
  2. If the entire cloud AI tier is unreachable, the system administrator receives a Telegram alert: `CRITICAL: Cloud AI Outage. Falling back to local offline mode.`
  3. The administrator issues `/fallback_local` in Telegram, switching script synthesis to a local quantized model (Ollama / Llama-3.2-3B) and TTS to offline Piper.
  4. Production rhythm continues with zero external cloud dependencies.

#### 3.3. Rogue Worker Process Termination
* **Trigger:** A rendering worker hangs indefinitely (e.g. Chromium zombie process).
* **Runbook:**
  1. The task watchdog tracks task execution time. Any task exceeding 300 seconds ($5\times$ normal duration) is flagged as `RUNAWAY_PROCESS`.
  2. The watchdog issues an OS-level kill on the child process PID.
  3. The current task is marked `FAILED`, and the job status transitions to `RECOVERING`.
  4. The workspace sandbox directory `storage/workspaces/{job_id}/` is cleaned of partial render artifacts.
  5. The job is requeued for a single retry (transitioning back to `RENDERING`). If it fails a second time, the job transitions to `FAILED` and requires human intervention via Telegram.
