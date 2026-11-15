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
| **Contract Tests** | Mock AI Router schemas, Mock single selected TTS contract, Mock Whisper aligner, Telegram payload builders. | `pytest` + `pytest-mock` | $< 10\text{ seconds}$ | **$0.00** |
| **Integration Tests** | SQLite WAL concurrency under load (verifying serialized single-writer queue on same host), atomic file renaming, workspace sandbox directory boundaries, FFmpeg audio normalization. | `pytest` with local filesystem & temporary SQLite DB | $< 30\text{ seconds}$ | **$0.00** |
| **E2E Smoke Tests** | End-to-end job execution from synthetic topic injection to final mastered preview MP4 using canned assets. | Full local backend + FFmpeg renderer | $< 90\text{ seconds}$ | **$0.00** |
| **Windows Reliability Tests** | Process-tree kill, Job Object containment, locked-file replace, UTF-8 round-trip, Windows path validation, single-instance lock, crash/restart recovery, publish reconciliation, backup/restore (§6.5–§6.16). | `pytest -m windows` on the Windows 11 host (primary) + GitHub Actions `windows-latest` | $< 120\text{ seconds}$ | **$0.00** (see CI note) |

#### 2.2. Target Platform & CI Matrix
* **The Windows 11 production host is the reference platform.** Every Phase 1 acceptance criterion must pass there. A Linux-only CI run does not count as verification.
* **CI matrix:**
  - `windows-latest` × Python 3.11 and 3.12 runs the whole suite, including tests marked `windows`.
  - `ubuntu-latest` × Python 3.11 runs the platform-neutral tests only (fast feedback).
* **CI cost note:** GitHub Actions bills Windows runner minutes at a higher multiplier than Linux minutes for private repositories. To stay at $0.00, the `windows-latest` job runs on pushes to `main` and on manual dispatch only, and developers run `pytest -m windows` locally on the host before merging. Public repositories are not billed for standard runners. (Cost implications are flagged for [COST_CONTROL.md](COST_CONTROL.md).)
* **Platform guards:** Windows-specific tests use `@pytest.mark.skipif(sys.platform != "win32")`. Tests must never pass by being skipped on the reference platform; the Windows CI job fails if any `windows`-marked test is skipped.
* **Test process hygiene:** Tests create their own `DATA_ROOT` under `tmp_path` (never the production `C:\GTA6CF\`), run with `PYTHONUTF8=1`, and terminate any spawned process tree in fixture teardown.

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
* **Mock Telegram Client:** Simulates incoming webhook button presses (`[Approve]` with target privacy selection `unlisted`/`public`, `[Request Revision]`, `[Reject]`) and asserts canonical transitions (`PENDING_REVIEW` -> `APPROVED`, `REVISION_REQUESTED`, `REJECTED`); a separate Phase 4 Publisher claims `APPROVED` and enters `PUBLISHING`.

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
* **Scenario:** Hard-kill the media-renderer child process tree halfway through an FFmpeg render. Windows has no `SIGKILL` (`signal.SIGKILL` raises `AttributeError`); use `taskkill /PID <child_pid> /T /F` or `Popen.kill()` (`TerminateProcess`). A fake renderer fixture (`python -c` that spawns two grandchildren and writes a partial `raw_render.tmp-*.mp4`) is used in Phase 1, and the selected FFmpeg path in Phase 3.
* **Verification:**
  1. The backend watchdog detects the dead task within 15 seconds.
  2. The job state is updated from `RENDERING` to `RECOVERING` (`recovery_attempts` incremented) and requeued.
  3. Only staged partial files (`*.tmp-*`) in `%DATA_ROOT%\storage\workspaces\{job_id}\` are pruned. Valid checkpoints (`script.json`, `voice.mp3`, `captions.json`) keep their checksums.
  4. No grandchild process from the killed tree is still alive (checked with `tasklist /FI "PID eq <pid>"` for each recorded PID).
  5. The job restarts from the rendering stage without re-running scriptwriting or voiceover.

#### 6.2. SQLite Concurrency & Single-Writer Stress Test
* **Scenario:**
  - **(a) In-process:** 20 concurrent asyncio tasks submit cost ledger entries and task updates through the `DatabaseWriter`.
  - **(b) Cross-process:** 4 `multiprocessing` (spawn) processes plus the backend writer each perform 50 `BEGIN IMMEDIATE` transactions, while a reader process holds repeated read transactions and a backup runs concurrently.
  - Threads alone do not reproduce file-lock contention, so (b) is mandatory.
* **Verification:**
  1. Zero `sqlite3.OperationalError: database is locked` exceptions occur, thanks to `BEGIN IMMEDIATE`, `busy_timeout`, and serialized write handling.
  2. **Negative control:** The same workload using deferred `BEGIN` with read-then-write transactions reproduces `SQLITE_BUSY`. This proves the test is sensitive to the defect.
  3. All ledger entries are written with complete ACID consistency (exact row count and sum).
  4. `PRAGMA integrity_check` returns `ok` afterwards, and `wal_checkpoint(TRUNCATE)` succeeds when idle.
  5. Connections report `journal_mode=wal`, `synchronous=2` (FULL), and `foreign_keys=1`.

#### 6.3. Budget Circuit Breaker Trip Test
* **Scenario:** Inject synthetic cost ledger entries totaling \$1.60 within a rolling 24-hour window (exceeding the $1.50 daily cap).
* **Verification:**
  1. The circuit breaker immediately locks the task dispatcher.
  2. Any newly submitted jobs are placed into `HOLD_BUDGET_EXCEEDED`.
  3. An emergency alert payload is formatted for Telegram delivery.

#### 6.4. Application Restart & Durable Job Recovery Test
* **Scenario:** Abruptly terminate the FastAPI application process (`taskkill /PID <backend.pid> /F`, i.e. `TerminateProcess`, the Windows equivalent of `SIGKILL`; deliberately **without** `/T`, so that only the Job Object can clean up the children) while a job is in the active `RENDERING` state with a fake renderer tree running. Restart the application.
* **Verification:**
  1. Coroutine state managed by `asyncio.TaskGroup` terminates, but SQLite durable job records remain intact.
  2. **Job Object containment:** Within 5s of the backend's death, every descendant (fake renderer and its grandchildren) is gone, before any restart.
  3. The single-instance lock is released by the OS, so the restarted backend acquires it immediately.
  4. The startup recovery sweep queries SQLite, discovers the unfinished job, marks the interrupted task `FAILED (interrupted_by_restart)`, and deletes orphaned `*.tmp-*` files.
  5. The interrupted job is transitioned to `RECOVERING` (`recovery_attempts = 1`) and requeued from its last valid checkpoint without re-running completed scriptwriting or audio generation.

#### 6.5. Poison-Job Crash Loop Test
* **Scenario:** A fake stage that hard-kills the backend process every time it runs. Restart the backend 4 times.
* **Verification:** `recovery_attempts` increments on each restart *before* the stage re-runs. After `MAX_RECOVERY_ATTEMPTS` (2) the job is `FAILED (recovery_limit_exceeded)`, the next restart does not run it, and other queued jobs proceed.

#### 6.6. Worker Exception Isolation Test
* **Scenario:** Job A's stage raises `RuntimeError` while job B is running and the Telegram poller mock is active.
* **Verification:** Job A's task is `FAILED` with the error recorded. Job B completes. The poller is never cancelled. A supervisor that raises is restarted with backoff and emits an `event_outbox` alert.

#### 6.7. Publishing Idempotency & Reconciliation Test (mock YouTube)
Each scenario asserts the **exact number of `videos.insert` calls**.
| Scenario | Expected Result | `videos.insert` calls |
|---|---|---|
| Crash after session URI persisted, before any bytes | Resume the same session, verify remote status/URL, then `PUBLISHED` | 1 |
| Crash after the final chunk; session status returns 200/201 | Verify remote status/URL, record `video_id`, then `PUBLISHED` | 1 |
| Session returns 404; uploads playlist contains the marker once | Verify remote status/URL, record `video_id`, then `PUBLISHED` | 1 |
| Session returns 404; marker not found | `PUBLISH_VERIFICATION_REQUIRED` + Telegram card | 1 |
| Marker found twice | `PUBLISH_VERIFICATION_REQUIRED` (duplicate alert) | as mocked |
| Human clicks "Not uploaded: retry upload" | New marker, new upload | 2 total |
| Restart while `PUBLISHING` | Sweep never auto-retries; reconciliation runs | 1 |
Additionally: `upload_session_uri` never appears in logs or `event_outbox`.

#### 6.8. Telegram Duplicate Callback & Authorization Test
* **Scenario:**
  - (a) The same privacy-selection callback is delivered twice concurrently.
  - (b) A stale card with an old `state_version` is clicked.
  - (c) `Approve` and `Reject` race.
  - (d) A callback arrives from a non-admin user ID.
* **Verification:**
  - (a) exactly one `PENDING_REVIEW → APPROVED` transition and one outbox event; Publisher separately claims approved work when Phase 4 begins; the duplicate is answered "Already processed".
  - (b) no state change.
  - (c) exactly one winner.
  - (d) no response and no state change.
  - In every case, clicking `[ Approve & Publish ]` alone changes no state.

#### 6.9. Checkpoint Integrity & Revision Invalidation Test
* **Scenario:**
  - (a) Complete a job to `PENDING_REVIEW`, request a revision, then crash during `SCRIPTING`.
  - (b) Corrupt one byte of `voice.mp3`.
  - (c) Change the voiceover text without changing the file.
* **Verification:**
  - (a) After restart, voicing and rendering re-run. The old `voice.mp3`, `captions.json` and `master.mp4` are in `superseded\r1\` with `is_valid = 0` and are never reused.
  - (b) The checksum mismatch invalidates the checkpoint, and the stage re-runs.
  - (c) The `input_sha256` mismatch invalidates the checkpoint.
  - An unchanged, valid checkpoint is always reused, with zero repeated paid calls (assert on the mock ledger).

#### 6.10. Backup, Verification & Restore Test
* **Scenario:** Run the backup while a writer process commits continuously. Then corrupt a backup copy (truncate it), and run rotation over 40 synthetic days.
* **Verification:**
  - The backup passes `integrity_check == 'ok'` and `foreign_key_check` (no rows), and its row counts are ≥ the source's counts at backup start.
  - A corrupted temp backup is rejected, and the previous good backup is untouched.
  - Rotation keeps exactly 7 daily, 4 weekly and 6 monthly backups, and deletes nothing outside the backup naming pattern.
  - Restore: the backend starts against the restored file in `WORKERS_ENABLED=false` mode.
  - Negative control: a plain `shutil.copy` of `factory.db` taken mid-write is shown to miss WAL-resident commits.

#### 6.11. Atomic Write & Locked-Target Test (Windows)
* **Scenario:**
  - (a) Replace a target that already exists.
  - (b) Replace while another handle holds the target open without `FILE_SHARE_DELETE` (simulating Defender or the uploader). The handle is released after 1s, or (c) never released.
  - (d) Have FFmpeg write a staged output.
* **Verification:**
  - (a) succeeds with `os.replace`; a guard test asserts the codebase never calls `os.rename` on staged files.
  - (b) succeeds within the retry budget.
  - (c) fails with `target_locked`, the verified temp file is preserved, and no partial target exists.
  - (d) a `master.tmp-xxxx.mp4` output is accepted by FFmpeg, while `master.mp4.tmp` is shown to fail (documents why).
  - Python-written files are fsynced before replace (checked with a mocked `os.fsync` call).

#### 6.12. Subprocess Execution Test (Windows)
* **Scenario & Verification:**
  - **(a) Event loop:** The helper runs a child successfully under both `WindowsProactorEventLoopPolicy` and `WindowsSelectorEventLoopPolicy`.
  - **(b) Production launch command:** Started with `--workers 1` and without `--reload`, a subprocess-using endpoint works.
  - **(c) Cancellation:** Cancelling the awaiting coroutine kills the child tree (no surviving PIDs).
  - **(d) Timeout:** A sleeping child is killed at its timeout.
  - **(e) No pipe deadlock:** A child writing more than 10MB to stderr completes, because output goes to a log file.
  - **(f) FFmpeg overwrite:** With the output already present, the FFmpeg invocation completes without hanging (`-y -nostdin`, `stdin=DEVNULL`).
  - **(g) No shell:** A guard test asserts that no code path executes `npx`, `.cmd` or `.bat` files, or uses `shell=True`.
  - **(h) Environment:** Child processes do not receive `TELEGRAM_BOT_TOKEN` or any `*_API_KEY` variable.
  - **(i) Whisper isolation:** A fake whisper worker that calls `os.abort()` fails only its task; the backend stays up.

#### 6.13. Workspace Isolation & Path Validation Test
* **Scenario:** Feed the validator this corpus: `..\x`, `../x`, `C:x`, `C:\Windows\x`, `\\?\C:\x`, `\\server\share\x`, `clip.mp4:ads`, `CON`, `nul.txt`, `COM1.mp4`, `x.`, `x ` (trailing space), `JOB_20261115_001` vs `job_20261115_001` (case), a junction inside the workspace pointing to `storage\shared`, and a long name where the host/toolchain actually rejects it (record measured boundary; do not impose an arbitrary limit).
* **Verification:** Every entry is rejected with `SecurityException`. The junction is not followed by cleanup. Cleanup of a workspace containing a hard link to a shared clip removes the link while the shared file still exists, is unchanged (checksum), and is still read-only. Cleanup refuses to run on jobs with retained user-review or active publishing artifacts; terminal/review states follow explicit retention rules.

#### 6.14. Single-Instance & DATA_ROOT Validation Test
* **Scenario & Verification:**
  - **(a) Second instance:** A second backend instance exits non-zero within 2s with a "lock held" message, and the first keeps running.
  - **(b) Stale lock after kill:** After the first instance is hard-killed, a new one starts (the OS released the lock).
  - **(c) Invalid DATA_ROOT:** A `DATA_ROOT` inside OneDrive, a UNC/network path when unsupported, or inside the repo makes startup refuse with a specific error. Non-ASCII paths and length limits are accepted unless an observed Windows/tool constraint justifies a specific limit.

#### 6.15. UTF-8 Round-Trip Test
* **Scenario:** Run a script containing curly quotes, an em dash, emoji and `é` through script JSON, the props file, the mock TTS/Whisper captions, and the subprocess log decode, with the process started **without** `PYTHONUTF8`.
* **Verification:** Bytes are identical after the round-trip, and there is no `UnicodeEncodeError`/`UnicodeDecodeError`. A guard test asserts that every `open()` in text mode passes `encoding=`.

#### 6.16. Secrets Redaction Test
* **Scenario:** Run the mock Telegram and YouTube clients with fake tokens (e.g. `bot123456:FAKE…`, generated in the test) at DEBUG log level. Raise an exception whose message includes a token. Refresh the OAuth token and kill the process during the token write.
* **Verification:** No fake token string appears in any log file or `event_outbox` row. After the kill, `youtube_token.json` is either the complete old token or the complete new one, never truncated. `.gitignore` covers `.env`, `secrets/`, `*.db*` and `*.zip`, checked with `git check-ignore`.

---

### 7. Phase 1 Reliability Test Checklist

The following must pass on the Windows 11 host before Phase 1 is accepted. Phase 3 items reuse the same harness with real tools.

| # | Test | Section | Blocks Task |
|---|---|---|---|
| 1 | Process-tree kill & Job Object containment | §6.1, §6.4, §6.12 | `TSK-P1-DB-02` |
| 2 | Cross-process `BEGIN IMMEDIATE` stress + negative control | §6.2 | `TSK-P1-DB-02` |
| 3 | Restart recovery + poison-job ceiling | §6.4, §6.5 | `TSK-P1-DB-02` |
| 4 | Worker exception isolation | §6.6 | `TSK-P1-DB-02` |
| 5 | Telegram duplicate/stale/unauthorized callbacks | §6.8 | `TSK-P1-TG-04` |
| 6 | Checkpoint integrity & revision invalidation (mock media) | §6.9 | `TSK-P1-FS-03` |
| 7 | Backup verify, rotation, restore | §6.10 | `TSK-P1-DB-02` |
| 8 | Atomic write & locked target | §6.11 | `TSK-P1-FS-03` |
| 9 | Subprocess helper (loop, timeout, cancel, pipes, env, no shell) | §6.12 | `TSK-P1-ENG-01` |
| 10 | Path validation & safe cleanup | §6.13 | `TSK-P1-FS-03` |
| 11 | Single instance & DATA_ROOT validation | §6.14 | `TSK-P1-ENG-01` |
| 12 | UTF-8 round-trip | §6.15 | `TSK-P1-ENG-01` |
| 13 | Secrets redaction & atomic token write | §6.16 | `TSK-P1-ENG-01` |
| 14 | Publish reconciliation (mock YouTube; harness built in P1, wired in P4) | §6.7 | `TSK-P4-PUB-01` |


### 8. Reconciliation verification gates

- **Research:** Feed endpoint contract fixture, duplicate handling, manual Rockstar URL intake, evidence URL/timestamp traceability, claim uncertainty and rights gate; no website scraping, caption downloading, Reddit or undocumented endpoints.
- **AI/cost:** One configured provider/model only; missing/stale model price blocks request. Integer micro-dollar reservation checks include outstanding reservations under concurrent calls; all-in report separates developer subscriptions.
- **TTS quality:** At least three representative scripts, blinded outputs, human rubric set before review, results recorded for intelligibility, pronunciation, pacing, artifacting and preference. Test only one selected TTS candidate at MVP acceptance.
- **STT:** Labeled audio fixture reports word timestamp/accuracy metrics, time, RAM and CPU/GPU configuration; compare local faster-whisper and Groq only during selection, then retain one production path.
- **Rendering:** FFmpeg template outputs validated by ffprobe; benchmark repeated runs on named Windows host; no hard-coded timing pass threshold until measurements exist. Verify exact binary/build licensing record.
- **Publishing:** `APPROVED` is distinct from `PUBLISHING`; test `videos.insert` ambiguous outcomes with exactly no blind second insert; all test uploads use explicit non-public privacy. `PUBLISHED` follows verified remote URL/status.
- **State register:** Exercise every allowed and forbidden transition in `ARCHITECTURE.md`, including terminal `REJECTED`/`CANCELLED`, version races, `PUBLISH_VERIFICATION_REQUIRED`, bounded recovery, and task lifecycle.
