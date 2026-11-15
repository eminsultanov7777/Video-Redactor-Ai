# Testing Strategy, Quality Assurance & Verification Suite
## GTA VI Content Factory & AI Agent City

---

### 1. Testing Philosophy & Zero-Cost Principles

In an autonomous content production pipeline, automated testing serves as the primary defense against both software bugs and financial drain.

Our testing methodology enforces four strict rules:
1. **Zero Paid API Calls in CI/CD:** Automated unit, integration, and regression tests **must never make live, paid calls** to Groq, ElevenLabs, OpenAI, or social media publishing APIs.
2. **Deterministic Mocking:** All external providers (LLM routers, TTS generators, Whisper transcribers, Telegram Bot, YouTube API) are encapsulated behind mockable protocol interfaces.
3. **Rigorous Quality Gates:** Scripts, audio files, and video renders must pass automated deterministic quality assertions (word counts, pacing bounds, audio loudness, frame counts) before human presentation.
4. **Resilience & Recovery Verification:** Testing must validate failure scenarios: power interruptions, network timeouts, corrupt B-roll files, and rate-limit circuit breakers.

---

### 2. The Testing Pyramid

```mermaid
graph BT
    E2E[End-to-End Pipeline Smoke Tests<br/>Full dry-run with mock assets]
    INT[Integration & Sandbox Tests<br/>Workspace isolation, atomic writes, SQLite WAL, FFmpeg]
    CONTRACT[Contract & Mock Provider Tests<br/>Pydantic schemas, Mock Router, Mock TTS, Mock Whisper]
    UNIT[Unit Tests<br/>Pure Python, heuristics, pacing calculations, regex, FTS5]

    UNIT --> CONTRACT
    CONTRACT --> INT
    INT --> E2E
```

#### 2.1. Test Suite Classification

| Level | Target Scope | Execution Environment | Target Duration | Cost |
|---|---|---|---|---|
| **Unit Tests** | Pydantic models, viral scoring heuristics, script word counters, file sanitizers, FTS5 BM25 query formatters (dense vector search deferred). | `pytest` local / GitHub Actions | $< 5\text{ seconds}$ | **$0.00** |
| **Contract Tests** | Mock AI Router schemas, Mock TTS audio generator (simulating online EdgeTTS and offline Piper), Mock Whisper aligner, Telegram payload builders. | `pytest` + `pytest-mock` | $< 10\text{ seconds}$ | **$0.00** |
| **Integration Tests** | SQLite WAL concurrency under load (verifying serialized single-writer queue on same host), atomic file renaming, workspace sandbox directory boundaries, FFmpeg audio normalization. | `pytest` with local filesystem & temporary SQLite DB | $< 30\text{ seconds}$ | **$0.00** |
| **E2E Smoke Tests** | End-to-end job execution from synthetic topic injection to final mastered preview MP4 using canned assets. | Full local backend + headless Remotion | $< 90\text{ seconds}$ | **$0.00** |

---

### 3. Mock Provider Infrastructure

To enable complete pipeline execution without external dependencies, the system provides dedicated test doubles:

```mermaid
classDiagram
    class IModelProvider {
        <<interface>>
        +call(prompt, max_tokens, temperature)
    }

    class MockModelProvider {
        +dict canned_responses
        +call(prompt, max_tokens, temperature)
        +simulate_rate_limit_error()
        +simulate_malformed_json()
    }

    class ITTSEngine {
        <<interface>>
        +synthesize(text, output_path)
    }

    class MockTTSEngine {
        +synthesize(text, output_path)  # Generates 45s silent/sine WAV
    }

    class IWhisperAligner {
        <<interface>>
        +transcribe(audio_path)
    }

    class MockWhisperAligner {
        +transcribe(audio_path)         # Returns synthetic word timestamps
    }

    IModelProvider <|.. MockModelProvider
    ITTSEngine <|.. MockTTSEngine
    IWhisperAligner <|.. MockWhisperAligner
```

* **Mock AI Router:** Returns pre-recorded, valid JSON script payloads matching `skills/v1/script_short.yaml`. Includes error simulation flags (`trigger_429=True`, `trigger_malformed=True`).
* **Mock TTS Engine:** Uses Python's built-in `wave` module to generate a lightweight 45-second PCM RIFF/WAV audio file with valid headers; for MP3 test paths, mounts a verified static synthetic test MP3 fixture without calling cloud TTS.
* **Mock Whisper Engine:** Generates deterministic linear word timestamps based on script word count (e.g. assigning each word ~0.35 seconds).
* **Mock Telegram Client:** Simulates incoming webhook button presses (`[Approve]` with target privacy selection `unlisted`/`public`, `[Request Revision]`, `[Reject]`) and asserts canonical state transitions (`APPROVED` -> `PUBLISHING`, `REVISION_REQUESTED`, `REJECTED`).

---

### 4. Automated Script Quality & Content Guardrails

Before any generated script moves to the voice synthesis stage, it must pass five deterministic quality gates implemented in `src/qa/script_validator.py`:

```mermaid
graph TD
    S[Generated Script JSON] --> Q1{Gate 1: Word Count Check<br/>115 <= words <= 130?}
    Q1 -- Fail --> R1[REJECT: Pacing Error]
    Q1 -- Pass --> Q2{Gate 2: Hook Duration Check<br/>Hook <= 12 words?}
    Q2 -- Fail --> R2[REJECT: Weak / Slow Hook]
    Q2 -- Pass --> Q3{Gate 3: Banned Clichés Check<br/>Zero banned phrases?}
    Q3 -- Fail --> R3[REJECT: Cliché Detected]
    Q3 -- Pass --> Q4{Gate 4: Blacklisted Debunked Lore Check<br/>Zero blacklisted claims?}
    Q4 -- Fail --> R4[REJECT: Fact Check Failed]
    Q4 -- Pass --> Q5{Gate 5: Media Rights Registry Check<br/>Every visual cue verified in registry?}
    Q5 -- Fail --> R5[REJECT: Unverified Media Asset]
    Q5 -- Pass --> PASS[PASS: Approved for Voice Synthesis]
```

#### 4.1. Banned Cliché List
Scripts containing any of the following expressions are instantly failed and re-routed for revision:
* *"Hey guys / What is up guys"*
* *"In this video / Today we are going to"*
* *"Rockstar just broke the internet"*
* *"Don't forget to like and subscribe"*
* *"Leave a comment down below"*
* *"Buckle up"* / *"Without further ado"*

#### 4.2. Blacklisted Hoaxes & Debunked Claims
The validator verifies that incoming scripts do not propagate known, debunked GTA VI rumors:
* *"GTA VI delayed to 2027"* (Unless verified by official Rockstar Newswire).
* *"Three playable protagonists"* (Officially confirmed as two: Jason and Lucia).
* *"Project Americas includes London / Tokyo"* (Debunked by verified map coordinates).

---

### 5. Media Pipeline Assertions (Audio, Video, Containers)

Every generated media artifact is inspected using automated FFprobe analysis:

* **Audio Quality Criteria:**
  - **Loudness:** Integrated loudness must measure $-14.0 \text{ LUFS} \pm 1.0 \text{ LUFS}$.
  - **True Peak:** Maximum true peak $\le -1.0 \text{ dBTP}$ (prevents digital clipping).
  - **Format:** Stereo 48.0 kHz, AAC or MP3 $\ge 192\text{ kbps}$.
* **Video Quality Criteria:**
  - **Resolution:** Exactly $1080 \times 1920$ pixels (Vertical 9:16 aspect ratio).
  - **Frame Rate:** $60.0 \text{ FPS} \pm 0.1 \text{ FPS}$ (Smooth gameplay motion).
  - **Duration:** Strictly between $35.0$ and $58.0$ seconds.
  - **Codec:** H.264 (High Profile, level 4.2), YUV420p color space for universal mobile playback.
  - **File Size:** Under $40\text{ MB}$ total.

---

### 6. Resilience, Rollback & Disaster Recovery Testing

Automated test scenarios simulate catastrophic operational failures:

#### 6.1. Worker Crash Recovery Test
* **Scenario:** Terminate the video compositor worker process (`SIGKILL`) halfway through a Remotion render.
* **Verification:**
  1. The backend watchdog detects the dead task within 15 seconds.
  2. The job state is updated from `RENDERING` to `RECOVERING` and requeued.
  3. The corrupt intermediate render files in `storage/workspaces/{job_id}/` are pruned.
  4. The job restarts from the rendering stage without re-running scriptwriting or voiceover.

#### 6.2. SQLite Concurrency & Single-Writer Stress Test
* **Scenario:** 20 concurrent threads on the same host simultaneously submitting cost ledger entries and updating task states under SQLite WAL mode.
* **Verification:**
  1. Zero `sqlite3.OperationalError: database is locked` exceptions occur due to busy timeout and serialized write handling.
  2. All 20 ledger entries are written with complete ACID consistency.
  3. WAL checkpointing proceeds without database corruption.

#### 6.3. Budget Circuit Breaker Trip Test
* **Scenario:** Inject synthetic cost ledger entries totaling \$1.60 within a rolling 24-hour window (exceeding the $1.50 daily cap).
* **Verification:**
  1. The circuit breaker immediately locks the task dispatcher.
  2. Any newly submitted jobs are placed into `HOLD_BUDGET_EXCEEDED`.
  3. An emergency alert payload is formatted for Telegram delivery.

#### 6.4. Application Restart & Durable Job Recovery Test
* **Scenario:** Abruptly terminate the FastAPI application process (`SIGKILL` on backend PID) while a job is in the active `RENDERING` state. Restart application.
* **Verification:**
  1. Coroutine state managed by `asyncio.TaskGroup` terminates, but SQLite durable job records remain intact.
  2. The application startup recovery reconciliation sweep queries SQLite and discovers the unfinished job.
  3. Interrupted job is transitioned to `RECOVERING` and automatically requeued from its last valid disk checkpoint without re-running completed scriptwriting or audio generation.
