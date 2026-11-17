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
| **E2E Smoke Tests** | End-to-end job execution from approved mock ResearchPackage/ContentPlan to one QC-passing Short and one QC-passing Long-form fixture MP4 with captions, thumbnail and metadata using canned assets. | Full local backend + FFmpeg | Host-measured targets | No paid API calls |
| **Windows Reliability Tests** | Process-tree kill, Job Object containment, locked-file replace, UTF-8 round-trip, Windows path validation, single-instance lock, startup/in-run recovery, format queue fairness, disk guard, publish reconciliation, backup/restore (§6.5–§6.16). | `pytest -m windows` on the Windows 11 host (primary); optional GitHub-hosted runner | Host-measured targets | Local run has no runner charge; GitHub-hosted private-repo usage may be billable |

#### 2.2. Target Platform & CI Matrix
* **The Windows 11 production host is the reference platform.** Every Phase 1 acceptance criterion must pass there. A Linux-only CI run does not count as verification.
* **CI matrix:**
  - `windows-latest` × Python 3.11 and 3.12 runs the whole suite, including tests marked `windows`.
  - `ubuntu-latest` × Python 3.11 runs the platform-neutral tests only (fast feedback).
* **CI cost note:** Trigger frequency does not make private-repository GitHub-hosted Windows minutes free. Run the required suite on the Windows 11 host; use GitHub-hosted Windows CI only with an accepted budget, or use a self-hosted runner. Public-repository standard runner minutes are not billed. See official [GitHub Actions billing documentation](https://docs.github.com/en/actions/how-tos/monitor-workflows/view-job-execution-time).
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

* **Mock AI Router:** Returns pre-recorded, valid JSON payloads matching both `script_short.yaml` and `script_longform.yaml`, tied to fixture ResearchPackages/ContentPlans. Includes error simulation flags (`trigger_429=True`, `trigger_malformed=True`).
* **Mock TTS Engine:** Uses Python's built-in `wave` module to generate deterministic fixtures; Long-form fixtures generate separate chapter audio segments. MP3 paths use a static synthetic test fixture without cloud TTS.
* **Mock Whisper Engine:** Generates deterministic linear word timestamps based on script word count (e.g. assigning each word ~0.35 seconds).
* **Mock Telegram Client:** Simulates incoming webhook button presses (`[Approve]` with target privacy selection `unlisted`/`public`, `[Request Revision]`, `[Reject]`) and asserts canonical transitions (`PENDING_REVIEW` -> `APPROVED`, `REVISION_REQUESTED`, `REJECTED`); a separate Phase 4 Publisher claims `APPROVED` and enters `PUBLISHING`.

---

### 4. Automated Script Quality & Content Guardrails

Before any generated script moves to voice synthesis, validate its selected format profile, approved ResearchPackage/ContentPlan, claim IDs and evidence, source freshness, sibling deliverable differentiation, glossary terms, pacing, banned content, rights references and media/fallback requirements. These deterministic checks do not establish factual truth; human review is still required.

```text
Approved ContentPlan -> format-specific script -> TTS/STT alignment -> canonical ASS captions
                     -> rights-checked asset timeline -> FFmpeg render -> qc_report.json
QC pass + all review artifacts ready -> PENDING_REVIEW -> explicit human decision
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

Every generated media artifact is inspected using `qc_report.json` and FFprobe/decode checks. Thresholds are profile-specific and measurable; editorial durations/resolutions/FPS remain configurable/TBD until approved and benchmarked.

* **Audio Quality Criteria:** Loudness target/tolerance, true peak, channels, sample rate and codec/bitrate are validated against the selected profile. Initial mastering values remain configurable pending review; QC separately detects clipping and silence.
* **Format-aware video checks:** aspect ratio and resolution match the selected profile (Shorts vertical/square; Long-form horizontal); codec, pixel format, FPS, full decode, duration target, safe zones and file limits match the versioned profile. Shorts technical eligibility is not the editorial target: standard square/vertical Shorts can be up to three minutes under current YouTube guidance. Exact project durations remain configurable.
* **QC checks:** claim IDs/status and glossary; hook/title duplication; script-to-caption text and timing; pronunciation flags; clipping/silence; black/frozen frames; missing/expired rights assets; complete timeline or explicit approved no-media fallback; aspect ratio, codec and full media decode; profile-specific thumbnail, metadata and chapter requirements.
* **Review gate:** Only a QC-passing job with `qc_report.json`, preview, script, cost report, metadata/chapters and thumbnail candidate may enter `PENDING_REVIEW`. QC is not a factual accuracy guarantee; human editorial and rights review remain mandatory.

---

### 6. Resilience, Rollback & Disaster Recovery Testing

Automated test scenarios simulate catastrophic operational failures:

#### 6.1. Worker Crash Recovery Test
* **Scenario:** Hard-kill the media-renderer child process tree halfway through an FFmpeg render. Windows has no `SIGKILL` (`signal.SIGKILL` raises `AttributeError`); terminate the exact child through the process handle the supervisor owns (`TerminateProcess`); never kill by PID tree or image name. A fake renderer fixture (`python -c` that spawns two grandchildren and writes a partial `raw_render.tmp-*.mp4`) is used in Phase 1, and the selected FFmpeg path in Phase 3.
* **Verification:**
  1. The backend watchdog detects the dead task within 15 seconds.
  2. The job state is updated from `RENDERING` to `RECOVERING` (`recovery_attempts` incremented) and requeued.
  3. Only staged partial files (`*.tmp-*`) in `%DATA_ROOT%\storage\workspaces\{job_id}\` that the checkpoint manifest does not record as verified-staged outputs are pruned. Valid script, voice-segment, alignment, ASS, timeline and chapter checkpoints retain their checksums.
  4. No grandchild process from the killed tree is still alive (checked through exact process handles opened with verified creation times for each recorded PID).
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
  4. The startup recovery sweep queries SQLite, discovers the unfinished job, marks the interrupted task `FAILED (interrupted_by_restart)`, and deletes only orphaned staged files that are not recorded as verified-staged outputs.
  5. The interrupted job is transitioned to `RECOVERING` (`recovery_attempts = 1`) and requeued from its last valid checkpoint without re-running completed scriptwriting or audio generation.

#### 6.5. Poison-Job Crash Loop Test
* **Scenario:** A fake stage that hard-kills the backend process every time it runs. Restart the backend 4 times.
* **Verification:** `recovery_attempts` increments on each restart *before* the stage re-runs. After the explicitly configured `MAX_RECOVERY_ATTEMPTS` test value of 2 is exceeded, the job is `FAILED (recovery_limit_exceeded)`, the next restart does not run it, and other queued jobs proceed. This test value is not an application default.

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
  - (a) After script revision, affected voice, alignment, ASS caption and render artifacts move to `superseded\r1\` with `is_valid = 0`; unaffected research/package artifacts are preserved.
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
* **Verification:** Every entry is rejected with `SecurityException`. The junction is not followed by cleanup. Cleanup of a workspace containing a hard link to a shared clip removes the link while the shared file still exists, is unchanged (checksum), and is still read-only. Cleanup refuses to run on jobs with retained user-review or active publishing artifacts. `ARCHIVED` workspaces remain read-only and retained; physical deletion is tested only through a separately configured retention pass, with no implicit default duration. Cleanup and archival read the committed job state through `JobStateSource`: a job whose committed state is non-terminal is refused even when the caller claims it is terminal, and an import-graph check confirms that the workspace module does not import the database layer.

#### 6.14. Single-Instance & DATA_ROOT Validation Test
* **Scenario & Verification:**
  - **(a) Second instance:** A second backend instance exits non-zero within 2s with a "lock held" message, and the first keeps running.
  - **(b) Stale lock after kill:** After the first instance is hard-killed, a new one starts (the OS released the lock).
  - **(c) Invalid DATA_ROOT:** A `DATA_ROOT` inside OneDrive, a UNC/network path when unsupported, or inside the repo makes startup refuse with a specific error. Non-ASCII paths and length limits are accepted unless an observed Windows/tool constraint justifies a specific limit.
  - **(d) Fail-closed host limits:** With the free-space floor, `MAX_RECOVERY_ATTEMPTS` or worker concurrency missing, zero, negative, non-numeric or unbounded, startup refuses with a specific error. With one profile's stage timeout or disk reservation missing/invalid, startup succeeds but dispatch for that profile is disabled and its jobs stay queued; the other profile still runs. A disk reservation that cannot be met leaves the job queued without starting the stage.

#### 6.15. UTF-8 Round-Trip Test
* **Scenario:** Run a script containing curly quotes, an em dash, emoji and `é` through script JSON, the props file, the mock TTS/Whisper captions, and the subprocess log decode, with the process started **without** `PYTHONUTF8`.
* **Verification:** Bytes are identical after the round-trip, and there is no `UnicodeEncodeError`/`UnicodeDecodeError`. A guard test asserts that every `open()` in text mode passes `encoding=`.

#### 6.16. Secrets Redaction Test
* **Scenario:** Run the mock Telegram and YouTube clients with fake tokens (e.g. `bot123456:FAKE…`, generated in the test) at DEBUG log level. Raise an exception whose message includes a token. Refresh the OAuth token and kill the process during the token write.
* **Verification:** No fake token string appears in any log file or `event_outbox` row. After the kill, `youtube_token.json` is either the complete old token or the complete new one, never truncated. `.gitignore` covers `.env`, `secrets/`, `*.db*` and `*.zip`, checked with `git check-ignore`.

#### 6.17. ResearchPackage, Evidence Graph & ContentPlan Reuse
* **Scenario:** Build one versioned package with multiple sources, claims and evidence locators; approve a plan containing one Long-form and multiple Shorts; expire a source/package; inject duplicate research usage and shared package charges.
* **Verification:** Many-to-many links preserve provenance; stale package requires refresh/explicit exception; human approval is required before fan-out; package actual cost is settled once and any deliverable allocation is non-additive; sibling deliverables must have distinct angles/hooks.

#### 6.18. Dual Format, Caption Builder & QC Gate
* **Scenario:** Produce a mock Short and Long-form artifact under each profile. Provide STT transcript differences, pronunciation errors, invalid claim IDs, unsafe caption lines, bad aspect ratio, silent/clipped audio, black/frozen frames, missing rights records and a corrupted media stream.
* **Verification:** Script text remains canonical in ASS; alignment/pronunciation differences are flagged; captions respect profile safe zones/styles; QC writes `qc_report.json`; every injected failure is reported; only passing jobs with preview/script/cost/metadata/thumbnail artifacts can enter `PENDING_REVIEW`.

#### 6.19. Segmented Long-form Retry, Storage & Fair Scheduling
* **Scenario:** Fail one chapter TTS/render, exhaust a reserved disk budget, hit a configured segment timeout, and run sustained Short/Long-form queues.
* **Verification:** Only failed/changed chapters repeat; valid chapter checkpoints survive; disk/timeout failures are bounded and recoverable; both formats receive service under sustained load; Long-form cannot monopolize the heavy-media slot.

#### 6.20. Asset Reuse, Thumbnail & Targeted Revision
* **Scenario:** Reuse an eligible asset across deliverables, expire/revoke its rights, omit a timeline interval, reject a thumbnail, and request each revision type (`metadata_only`, `thumbnail_only`, `rerender`, `chapter_specific`, `script_revision`). Simulate YouTube processing before thumbnail attachment and a failed thumbnail readback.
* **Verification:** Rights are checked at asset and usage level; coverage gap blocks render unless fallback is approved; thumbnail appears in the review package and is attached/read back only after processing; video insert is not repeated for thumbnail retry; unaffected upstream artifacts and costs are reused. Each revision type invalidates exactly the artifacts whose recorded input hashes changed and restarts at the stage defined in ARCHITECTURE §2.2.3; no paid call is repeated for an unchanged input.

#### 6.21. Production Admission & Plan/Package Eligibility
* **Scenario:** Using synthetic package/plan rows in Phase 1 (real Phase 2 records later), attempt job admission from plans in `DRAFT`, `STALE`, `SUPERSEDED` and `REVOKED`, from an `APPROVED` plan whose package is `STALE`/`REVOKED` or past `freshness_expires_at`, and twice for the same deliverable while its first job is non-terminal. Then admit a valid job and, while it is mid-pipeline, (a) revoke the plan, (b) let the package TTL expire, (c) request a plan revision, and (d) race a revocation against a stage transition and against a production reservation. Finally re-approve or rebind and resume.
* **Verification:** Every invalid admission is refused with no job row, no reservation and no outbox event except the refusal audit; the duplicate admission is refused. Mid-pipeline, the next stage transition, approval callback or production reservation moves the job to `HOLD_ELIGIBILITY_REVIEW` and no further paid reservation succeeds; an in-flight reserved call settles and is checkpointed but does not advance the job. Under each race exactly one compare-and-set commits and the guard observes the committed status. `RESEARCHING` makes no paid reservation. Package research cost is booked once to the package. Re-approval resumes at the held stage; rebind to a new version re-runs only stages whose pinned research input hash changed.

#### 6.22. Pre-Upload Rights & Expiry Re-check (mock YouTube)
* **Scenario:** For an `APPROVED` job, before the Publisher claim: expire one used asset, revoke another, move one to `RIGHTS_REVIEW_REQUIRED`, remove YouTube from one asset's `allowed_platforms`, downgrade one `commercial_use_status`, and revoke the pinned plan. Run each case separately and also one passing case.
* **Verification:** Each failing case commits `APPROVED → HOLD_ELIGIBILITY_REVIEW` with the failing asset IDs/reason and a Telegram alert; no `publish_marker`, upload session or `videos.insert` call occurs; nothing is retried automatically; resolution returns the job to `PENDING_REVIEW` for fresh approval. The passing case proceeds to `PUBLISHING`.

---

### 7. Phase 1 Reliability Test Checklist

The following must pass on the Windows 11 host before Phase 1 is accepted. Phase 3 items reuse the same harness with real tools.

| # | Test | Section | Blocks Task |
|---|---|---|---|
| 1 | Process-tree kill & Job Object containment | §6.1, §6.4, §6.12 | `TSK-P1-HOST-10`, `TSK-P1-REC-11` |
| 2 | Cross-process `BEGIN IMMEDIATE` stress + negative control | §6.2 | `TSK-P1-DB-02` |
| 3 | Restart recovery + poison-job ceiling | §6.4, §6.5 | `TSK-P1-REC-11` |
| 4 | Worker exception isolation | §6.6 | `TSK-P1-DB-02` |
| 5 | Telegram duplicate/stale/unauthorized callbacks | §6.8 | `TSK-P1-TG-04` |
| 6 | Checkpoint integrity & revision invalidation (mock media) | §6.9 | `TSK-P1-FS-03` |
| 7 | Backup verify, off-device copy, rotation, restore | §6.10 | `TSK-P1-BCK-09` |
| 8 | Atomic write & locked target | §6.11 | `TSK-P1-FS-03` |
| 9 | Subprocess helper (loop, timeout, cancel, pipes, env, no shell) | §6.12 | `TSK-P1-ENG-01` |
| 10 | Path validation & safe cleanup | §6.13 | `TSK-P1-FS-03` |
| 11 | Single instance & DATA_ROOT validation | §6.14 | `TSK-P1-ENG-01` |
| 12 | UTF-8 round-trip | §6.15 | `TSK-P1-ENG-01` |
| 13 | Secrets redaction & atomic token write | §6.16 | `TSK-P1-ENG-01` |
| 14 | Publish reconciliation (mock YouTube; harness built in P1, wired in P4) | §6.7, §6.20 | `TSK-P4-PUB-01` |
| 15 | ResearchPackage/ContentPlan evidence and one-time shared cost | §6.17 | `TSK-P2-RPK-08`, `TSK-P2-PLAN-09` |
| 16 | Both formats, canonical ASS captions and QC-before-review | §6.18 | `TSK-P3-CAP-07`, `TSK-P3-QC-11`, `TSK-P3-GATE-08` |
| 17 | Long-form segment retries, disk limits and fair queue | §6.19 | `TSK-P3-SEG-14` |
| 18 | Asset use, thumbnail reconciliation and targeted revisions | §6.20 | `TSK-P3-AST-09`, `TSK-P3-REV-12`, `TSK-P4-PUB-01` |
| 19 | Windows host runtime, hydrated skills, fonts/libass and disk reservation | Host task / §6.11–§6.15, §6.19 | `TSK-P1-HOST-10` |
| 20 | Production admission and plan/package eligibility guard (synthetic rows in P1) | §6.21 | `TSK-P1-DB-02`, `TSK-P1-BUD-06`, `TSK-P1-GATE-08`, `TSK-P2-PLAN-09` |
| 21 | Fail-closed host limit configuration | §6.14 | `TSK-P1-ENG-01`, `TSK-P1-HOST-10` |
| 22 | Pre-upload rights and expiry re-check (mock YouTube) | §6.22 | `TSK-P4-PUB-01` |


### 8. Reconciliation verification gates

The native Windows Job Object smoke suite is opt-in and runs a separate driver
process. The default suite skips it. On the qualified Windows host, run:

```powershell
$env:GTA6CF_RUN_WINDOWS_SMOKE = '1'
uv run --python 3.13 python -m pytest tests/test_windows_job_smoke.py -q
```

The smoke test tracks only child processes created by its driver, using exact
process handles and creation times. It verifies job close, driver termination,
timeout, cancellation, and cleanup after the direct child exits; it does not
send console events or assign the pytest runner to a Job Object.

- **Research:** Feed endpoint contract fixture, duplicate handling, manual Rockstar URL intake, evidence URL/timestamp traceability, claim uncertainty and rights gate; no website scraping, caption downloading, Reddit or undocumented endpoints.
- **AI/cost:** One configured provider/model only; missing/stale model price blocks request. Integer micro-dollar reservation checks include outstanding reservations under concurrent calls; all-in report separates developer subscriptions.
- **TTS quality:** At least three representative scripts, blinded outputs, human rubric set before review, results recorded for intelligibility, pronunciation, pacing, artifacting and preference. Test only one selected TTS candidate at MVP acceptance.
- **STT:** Labeled audio fixture reports word timestamp/accuracy metrics, time, RAM and CPU/GPU configuration; compare local faster-whisper and Groq only during selection, then retain one production path.
- **Rendering:** FFmpeg template outputs validated by ffprobe; benchmark repeated runs on named Windows host; no hard-coded timing pass threshold until measurements exist. Verify exact binary/build licensing record.
- **Publishing:** `APPROVED` is distinct from `PUBLISHING`; test `videos.insert` ambiguous outcomes with exactly no blind second insert; all test uploads explicitly set `unlisted`. Thumbnail upload waits for processing and is read back; thumbnail retry never repeats video insertion. `PUBLISHED` follows verified video URL/status and thumbnail result.
- **State register:** Exercise every allowed and forbidden transition in `ARCHITECTURE.md`, including terminal `REJECTED`/`CANCELLED`, version races, `PUBLISH_VERIFICATION_REQUIRED`, bounded recovery, and task lifecycle.
