# Cost Control, Unit Economics & Budget Governance
## GTA VI Content Factory & AI Agent City

---

### 1. Cost Control Philosophy & Category Breakdown

The financial viability of the GTA VI Content Factory rests on strict unit economic control. While traditional human-edited or brute-force AI video workflows cost between \$5.00 and \$25.00 per video, our pipeline establishes an **operational target assumption of $\le \$0.50$ per 45-second video**. 

> [!IMPORTANT]
> The **$\le \$0.50$ per video metric is an architectural planning assumption and operational target**, not an empirically verified fact. It must be rigorously measured and validated across all seven distinct cost categories during the Phase 4 benchmark trial run.

#### 1.1. Seven Independent Cost Categories

To prevent hidden financial overhead, costs are segregated into seven independent accounting categories:

| # | Cost Category | Description & Scope | Target MVP Stack | Projected Unit Cost (USD) | Fallback / Scaled Stack |
|---|---|---|---|---|---|
| **C1** | **AI Inference** | LLM prompt & completion tokens (scripting, hook generation, tagging). | Catalog Tier 1 & Tier 2 Models (verified in [config/model_catalog.yaml](config/model_catalog.yaml)) | **~$0.0008 – $0.0020** | Catalog Tier 3 / Flagship Models (~$0.0060) |
| **C2** | **Subscriptions** | Third-party platform & software subscriptions. | None in initial dev; Remotion licensing review required (TBD). | **$0.00 (subject to review)** | Remotion for Automators / Commercial license ($TBD); Poe subscription |
| **C3** | **Voiceover** | Audio speech synthesis and character narration. | Microsoft EdgeTTS Online Service (Free Tier) | **$0.0000** | ElevenLabs paid characters (~$0.0225); Local Piper TTS ($0.00 offline) |
| **C4** | **Rendering Compute** | CPU/GPU cycles for headless Chromium Remotion compositing and FFmpeg. | Local Host Workstation (Clamped to N=1 render worker) | **$0.0000 (direct API)** | Cloud headless rendering service (~$0.1500) |
| **C5** | **Infrastructure & Hosting** | Backend hosting, network bandwidth, and static IP. | Existing Local Host Machine & Internet Connection | **$0.0000 (direct added)** | Cloud VPS / dedicated render server ($15–$30/mo) |
| **C6** | **Storage** | SSD space for B-roll depot, SQLite WAL database, and workspace caches. | Local Host NVMe SSD (~50GB allocated storage) | **$0.0000 (direct added)** | Managed AWS S3 / Cloudflare R2 backup storage (~$0.015/GB) |
| **C7** | **Development Tools** | Authoring IDEs, AI coding assistants (Antigravity, Claude Code, Codex). | Isolated to Developer Time only; excluded from runtime per-video metric. | **$0.0000 (runtime cost)** | Developer tool subscriptions (tracked separately in engineering tooling budget) |
| **--** | **Total Operating Unit Cost** | **Comprehensive Production Sum (C1 through C6)** | **Target MVP Operating Stack** | **~$0.0008 – $0.0500\*** | **Unconstrained Premium Stack: ~$0.35+** |

*\*Target assumption assumes zero subscription fees for Remotion in MVP stage, pending formal licensing eligibility check. All provider token prices, cloud API rates, and free service assumptions (e.g., EdgeTTS availability) are subject to empirical verification during Phase 3 implementation.*

#### 1.2. Remotion Licensing Verification Requirement
The system does not assume that automated internal video production automatically incurs commercial fees:
* **Remotion Public License Terms:** Remotion's public terms grant a **Free License** to eligible individuals and organizations of up to 3 people, which explicitly includes automated video creation.
* **Remotion for Automators:** The "Remotion for Automators" tier is designed for Company License holders (organizations with >3 people) and has a $100/month minimum.
* **Operational Action:** Before deploying Phase 4 automated production, an eligibility check will be conducted to verify that our small team size ($\le 3$ people) qualifies for the Free License. The project does not assume an automatic $100/mo fee without review. If team size scales, licensing fees will be booked under Category C2.

---

### 2. Financial Ledger Database Schema (`cost_ledger`)

Every external API interaction, token transaction, and compute cycle is metered and appended to the immutable `cost_ledger` table.

```sql
CREATE TABLE cost_ledger (
    ledger_id VARCHAR(36) PRIMARY KEY,
    job_id VARCHAR(36) NOT NULL,
    task_id VARCHAR(36) NOT NULL,
    department VARCHAR(32) NOT NULL,
    cost_category VARCHAR(32) NOT NULL,   -- 'AI_INFERENCE', 'SUBSCRIPTIONS', 'VOICEOVER', 'RENDERING_COMPUTE', 'INFRASTRUCTURE', 'STORAGE', 'DEV_TOOLS'
    provider VARCHAR(32) NOT NULL,        -- 'groq', 'deepseek', 'elevenlabs', 'openai'
    model_name VARCHAR(64) NOT NULL,      -- 'catalog_model_id', 'eleven_multilingual_v2'
    units_type VARCHAR(16) NOT NULL,      -- 'tokens', 'characters', 'seconds'
    units_input INTEGER DEFAULT 0,
    units_output INTEGER DEFAULT 0,
    cost_usd NUMERIC(10, 6) NOT NULL,     -- Micro-dollar precision ($0.000001)
    latency_ms INTEGER NOT NULL,
    logged_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(job_id) REFERENCES jobs(job_id),
    FOREIGN KEY(task_id) REFERENCES tasks(task_id)
);

CREATE INDEX idx_ledger_job_id ON cost_ledger(job_id);
CREATE INDEX idx_ledger_category ON cost_ledger(cost_category);
CREATE INDEX idx_ledger_logged_at ON cost_ledger(logged_at);
```

---

### 3. Reconciled Budget Caps & Circuit Breakers

To guarantee that runaway loops, prompt bugs, or unexpected traffic never result in bill shocks, the system enforces automated financial circuit breakers:

```mermaid
graph TD
    API[Incoming API Call Request] --> BC{Check Job, Daily & Monthly Spend}
    BC -->|Spend < 80% Daily Limit| OK[Execute Call & Record Ledger]
    BC -->|Spend >= $1.20 (80% Daily)| WARN[Execute Call + Send Telegram Warning Alert]
    BC -->|Spend >= Daily Cap OR Remaining Month Exhausted| KILL[TRIP CIRCUIT BREAKER:<br/>Hard Queue Freeze & Emergency Telegram Alert]
    BC -->|Job Spend > $0.75| ABORT[ABORT JOB:<br/>Flag job as HOLD_BUDGET_EXCEEDED]
```

#### 3.1. Reconciled Threshold Limits

| Threshold Level | Metric Limit | System Action | Notification Channel |
|---|---|---|---|
| **Per-Video Target (Assumption)** | $\le \$0.50$ per video | Target planning assumption; audited in Phase 4 benchmark. | Metric Telemetry |
| **Per-Job Hard Cap** | $\$0.75$ per video job | Terminate active job immediately; mark `HOLD_BUDGET_EXCEEDED`. | Telegram High-Priority Alert |
| **Daily Warning Threshold** | $\$1.20$ (80% of daily cap) | Allow processing; flag warning in `/status`. | Telegram Admin Notification |
| **Daily Hard Cap** | $\$1.50$ per rolling 24h\* | **Freeze queue.** Reject new jobs; complete in-flight renders. | Telegram High-Priority Alert |
| **Monthly Budget Hard Cap** | $\$50.00$ per calendar month | **Hard stop.** Disable all paid API clients until reset. | Telegram + Console Emergency Banner |

*\*Dynamic Daily Cap Rule: Daily spending must also strictly respect the remaining monthly budget:*
$$\text{Effective Daily Limit} = \min\left(\$1.50, \; \$50.00 - \sum \text{month\_spend\_to\_date}\right)$$

#### 3.2. Automated Reset Mechanism
The rolling 24-hour balance is computed dynamically via:
```sql
SELECT SUM(cost_usd) FROM cost_ledger WHERE logged_at >= datetime('now', '-24 hours') AND cost_category != 'DEV_TOOLS';
```
If the circuit breaker trips, an administrator can manually override the lock via the Telegram command `/override_budget {amount}` after investigating the root cause.

---

### 4. Zero-Cost & Local Fallback Matrix

When external APIs encounter rate limits, billing caps, or network outages, the system degrades gracefully to local, zero-cost deterministic alternatives:

```mermaid
flowchart LR
    subgraph Voice Synthesis
        TTS_PRI[ElevenLabs API] -->|Fallback on RateLimit/Budget| TTS_ALT1[EdgeTTS Neural - Free]
        TTS_ALT1 -->|Fallback on Offline| TTS_ALT2[Local Piper TTS - Offline]
    end

    subgraph Transcription & Timing
        W_PRI[Local faster-whisper - Free] -->|Fallback on High CPU Load| W_ALT[Whisper API - $0.006/min]
    end

    subgraph LLM Scriptwriting
        LLM_PRI["Tier 2 Catalog Model (Primary)<br/>verified in config/model_catalog.yaml"] -->|Fallback on 429 Error| LLM_ALT1["Tier 2 Catalog Model (Secondary)<br/>verified in config/model_catalog.yaml"]
        LLM_ALT1 -->|Fallback on Budget Cap| LLM_ALT2[Local Ollama / Offline Fallback Model]
    end
```

#### 4.1. EdgeTTS Online Service vs. Local Offline Piper TTS
* **EdgeTTS Technology (Online Free Tier):** Uses Microsoft's online Edge Neural Speech service endpoint via Python `edge-tts`.
  - **Network Dependency:** EdgeTTS is an **online service**, not a local engine. It requires active internet access and relies on Microsoft's cloud endpoints.
  - **Cost:** **$0.00** direct API fee (no API key required).
  - **Audio Quality:** Extremely high naturalness (voices like `en-US-ChristopherNeural` and `en-US-GuyNeural`).
  - **Operational Strategy:** Serves as the primary default online voice synthesizer for MVP development and standard daily Shorts.
* **Piper TTS (Genuinely Local Offline Fallback):** High-speed, local neural text-to-speech running entirely on local CPU hardware.
  - **Network Dependency:** **100% offline and local**. Operates without internet connectivity.
  - **Operational Strategy:** Serves as the ultimate zero-network fallback if external internet or Microsoft endpoints are unavailable.
* **ElevenLabs (Premium Commercial Cloud):** Reserved for flagship high-impact productions requiring customized character voices.

#### 4.2. Local Whisper via `faster-whisper`
* **Technology:** CTranslate2 implementation of OpenAI Whisper (`faster-whisper`).
* **Cost:** **$0.00** running on host hardware.
* **Performance:** Transcribes and extracts word-level timestamps from a 45-second audio clip in **<1.8 seconds** using `base.en` on an NVIDIA GPU (or ~4.5 seconds on a modern multi-core CPU).
* **Operational Strategy:** Always run Whisper locally; bypass OpenAI Whisper API entirely unless host machine memory is completely saturated.

---

### 5. Deterministic Operational Cost Defenses

To ensure tokens are never wasted on administrative or structural overhead:

1. **Prompt Stripping:** Strip all indentation and comments from system prompts prior to network transit.
2. **Context Compression:** Pre-filter incoming Reddit/forum text through deterministic keyword extractors (e.g., counting mentions of "Vice City", "Jason", "Lucia", "release date") before sending context to LLMs.
3. **Response Length Budgeting:** Calculate spoken reading pacing at ~2.6–2.8 words/second:
   $$\text{Target Words} = \text{Target Duration (s)} \times 2.7 \text{ words/sec}$$
   For a 45-second video: $45 \times 2.7 \approx 122 \text{ words}$ (enforcing bounds of $115–130$ words).
   We set `max_tokens = 500` for structured script JSON output, completely eliminating runaway generation while leaving ample headroom for scene visual cues and SFX tags.
4. **Permanent Checkpoint Caching:** Once a topic's verified facts or scene descriptions are generated, they are cached in SQLite. If a job fails at the video rendering stage, **the script and audio are never re-generated**—the pipeline resumes from the exact point of failure.
