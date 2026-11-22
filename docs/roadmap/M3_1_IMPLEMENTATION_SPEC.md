# M3.1 Implementation Specification — Sequential AI Research-to-Script Workflow

**Status:** implementation-ready specification. Nothing in it is implemented. It was prepared on
`prep/m3-1-workflow-spec` from `f1efe469` (`integration/m3-0-b`: the M3.0-B backend `a503b79`/`98734b8` plus the
M3.0-B frontend).

**Scope:** this document turns blueprint §3 (agent contracts), §8 (workflow and gates), §9 (persistence) and §10
("M3.1") into concrete contracts, an implementation sequence and tests. It does not restate the blueprint.

**Model execution stays disabled** until the blockers in §2 are resolved (feature flag
`STUDIO_ENABLE_AI_WORKFLOWS`, default `false`).

**Revision 2** (after a review of `df9d898`):
* §3.2, §10.2 and §10.3: a valid evidence strategy for extracted HTML, using derived extraction records and an
  `extract_quote` locator, instead of claiming that extracted quotes pass raw-snapshot validation.
* §10.1: both gateway limits, with deterministic splitting and explicit refusal.
* §5.3 and §12: a fail-closed confidential flag, with its API and UI.
* §3.5 and §4: a six-step Fact Checker that persists deterministic findings before generation.
* §1 and §12: read-only GET routes and transactional reconciliation.
* §6: exact AgentSpec byte framing.
* §13: tests for each of these.

**Revision 3** (after a review of `6215836`):
* **Race-safe provider dispatch** (§1.2, §4, §5.2, §5.3.1, new §5.4, §8, §11, §12, §13). An atomic
  `consumed → dispatched` boundary, re-checking confidentiality, is committed in one short `BEGIN IMMEDIATE`
  transaction immediately before the gateway call. It is serialised against the cloud-processing disable
  transaction, which now revokes `granted` and `consumed` authorizations alike.
* **One result contract for multi-record stages** (§1.1, §1.2, §3.1, §3.5, §4, §12.1, §12.3, §13). There is no
  singular `output_ref`. Each produced record gets its own immutable `workflow_stage_outputs` row, so the Fact
  Checker exposes both reports with their hashes.
* **Consistency pass** (after `47bc487`):
  * Accurate dispatch wording: `dispatched` means authorized, not received. A new `provider_contact` indicator is
    derived from the ledger.
  * An explicit `OUTPUT_KIND_RANK` ordering.
  * T-CAN-1 refers to the dispatch boundary.

---

## 0. Ground rules carried over from the existing code

| Rule | Where it is already enforced |
|---|---|
| **One queue.** Long work runs as typed jobs in the M1 `JobRunner` (leases, heartbeats, cancellation, checkpointed steps, retry policies `resume`, `fail`, `verify`). | `backend/app/jobs/runtime.py`, `queue.py`, `catalog.py` |
| **One gateway.** Every model request is one ledgered attempt through `ModelGateway.generate(request, attribution=, timeout_seconds=)`, with no retries, no failover and no model substitution. The ledger row is written before the provider call, and a duplicate `idempotency_key` is refused. | `backend/app/ai/gateway.py`, `ledger.py`, `contracts.py` |
| **Generation gate.** Only an enabled model whose availability is `available` and whose provider is enabled with a key can generate. OpenRouter models stay `unknown` and cannot generate (M2 G3). | `backend/app/ai/manager.py` (`resolve_for_generation`) |
| **Gateway limits.** At most 64 messages, 32,000 characters per message, 128 KiB of prompt, 131,072 output tokens and a 600 s timeout. | `backend/app/ai/contracts.py` |
| **Evidence model.** Immutable source snapshots, package and plan versions with `content_sha256`, locator checks, append-only hash-bound approvals, and stale state computed on read. | `backend/app/research/`, `docs/roadmap/M3_0_B_API_CONTRACT.md` |
| **Secrets.** Never in job payloads, results, logs, artifacts or the database. Payloads are scanned (`_check_payload`) and logs redacted. | `queue.py`, `logging_setup.py` |

**No orchestration framework.** Google ADK and its peers are not used. The workflow is four sequential job types
plus ordinary Python state transitions. Every requirement here (sequencing, gates, checkpoints, cancellation,
accounting) is already met by `JobRunner` and `ModelGateway`. ADK would add a second session and state model and
a second model-integration surface that bypasses the ledger, with no capability this design lacks (blueprint §4
reaches the same conclusion). Revisit only on a measured need, through an ADR.

---

## 1. Workflow architecture

```
 source snapshots (M3.0-B, human-admitted)
        │  POST …/workflow-runs/{run}/stages/research            (explicit user action plus authorization)
        ▼
 [job ai.workflow.research] ─► research package version (origin=agent, draft)
        │  human: approve or reject the package version (M3.0-B route)              ◄── gate G-R
        ▼
 [job ai.workflow.strategy] ─► content plan version (origin=agent, draft)
        │  human: approve or reject the plan version (M3.0-B route)                 ◄── gate G-P
        ▼
 [job ai.workflow.script]   ─► script version (draft)
        │  (automatic? no: the user starts the fact check explicitly)
        ▼
 [job ai.workflow.factcheck]─► fact-check report bound to the script version hash
        │  human: approve or reject the script version together with its report     ◄── gate G-S
        ▼
 approved script (input to M4; nothing further in M3.1)
```

* **Workflow run** (`workflow_runs`) holds product facts: project, topic and research package. Its state is
  derived (§1.1). It never holds a lease, retry or heartbeat; those belong to the job.
* **Stage run** (`workflow_stage_runs`) is one attempt at one stage. It links to exactly one job and one paid-use
  authorization, and records the AgentSpec version and hash, the model reference, and the input and output hashes.
* **No stage starts automatically.** Each stage needs a user request (`POST …/stages/<stage>`) whose gate is met
  when it is made, and again when the job starts. A finished job leaves the run in an `awaiting_*` state and frees
  its worker slot (blueprint §9).
* **Workflow run states:**

| State | Meaning | Leaves by |
|---|---|---|
| `draft` | The run is created and no stage has run | start research |
| `research_running` | An `ai.workflow.research` job is queued or running | job outcome |
| `awaiting_research_approval` | A package version exists | approve leads to `ready_for_strategy`; reject or start a new attempt leads back to `draft` |
| `ready_for_strategy` | The package version is effectively approved (M3.0-B review state) | start strategy |
| `strategy_running` / `awaiting_plan_approval` / `ready_for_script` | Analogous, for the plan | |
| `script_running` / `ready_for_factcheck` | A script version exists | start the fact check |
| `factcheck_running` / `awaiting_script_approval` | A report exists for the script version hash | approve leads to `script_approved` |
| `script_approved` | Terminal for M3.1 | — |
| `stage_failed` | The last stage run failed or needs verification (`failed_stage`, `error_category` recorded) | the user starts a new attempt or abandons the run |
| `abandoned` | Explicit user action; nothing is deleted | — |

### 1.1 State is derived on read, and reads are read-only

* **Nothing derived is stored.** `workflow_runs` has **no `state` column**. The database holds only facts:
  * the run row (project, topic, research package, `version`, `abandoned_at`);
  * the stage-run rows;
  * the job rows they reference;
  * the M3.0-B versions and approvals;
  * the script and fact-check records.
* **`derive_run_state(session, run)`** is a pure function, run inside the request's read transaction. It returns
  `{state, failed_stage, error_category, stale_reasons, next_allowed_stage}` from those facts, using the table
  above. It works like M3.0-B's `package_version_review`.
* **Every `GET` is strictly read-only.** It opens `Database.read()` (a deferred `BEGIN`), never writes, never
  enqueues and never "repairs". If upstream data became stale (§9), the read **reports** that the run is back at
  the earliest stage whose input is no longer effectively approved, with the reasons. Nothing has to be written for
  that to be true, because the state was never stored.
* **Stage-run status is also derived.** The status comes from the joined `jobs.status`:

| `jobs.status` | Stage-run status |
|---|---|
| `queued`, `running` | `running` |
| `succeeded` | `succeeded` |
| `failed` | `failed` |
| `cancelled` | `cancelled` |
| `needs_verification`, or `interrupted` with the VERIFY policy | `needs_verification` |

* **The only stored per-stage outcome facts** are `error_category` on the stage run and the immutable
  `workflow_stage_outputs` rows, one per produced record (§3.1).

### 1.2 Where writes happen (the single-writer rules)
Every mutation runs in one `BEGIN IMMEDIATE` transaction (`Database.write()`), and gates are checked inside that
same transaction against the derived state.

| Mutation | Writer | Done atomically in one transaction |
|---|---|---|
| Create a run | API (`POST …/workflow-runs`) | Insert the run and its research package |
| Create an authorization | API | Check the gates, project confidentiality (§5.3) and the model; insert the authorization |
| Start a stage | API | Derive the run state and require `next_allowed_stage == stage`; check freshness; require the authorization to be `granted`, matching and unexpired. Then insert the stage run, insert the job row, and link them. This uses a new `JobQueue.enqueue_in(session, …)` that runs inside the caller's transaction, with the same validation as `enqueue`. A stage run without its job, or a job without its stage run, can never be committed. |
| Consume the authorization | Worker step `1-authorize` | Re-check confidentiality; compare-and-set `granted → consumed` with `consumed_by_job_id` |
| **Cross the dispatch boundary** | Worker, phase A of the generate step (§5.4) | Re-read `projects.confidential` and the opt-in; require the authorization to be `consumed` by this job; compare-and-set `consumed → dispatched` with `dispatched_at`. Commit, **then** call the gateway outside any transaction. |
| Disable cloud processing | API (`POST …/cloud-processing/disable`) | Set `confidential = 1` and clear the opt-in. Revoke every `granted` **and** `consumed` authorization of the project (`revoked_reason = cloud_processing_disabled`). Return the authorizations that were already `dispatched` (§5.4). |
| Persist an output | Worker step `persist` (and Fact Checker `3-precheck`) | Insert the domain record with UNIQUE `created_by_stage_run_id` **and** its `workflow_stage_outputs` row in the same transaction, and re-check the gate |
| Record a failure category | Worker, in the handler's failure path before it raises `StageFailed(category)`, through `ctx.run_blocking` | Set `error_category` on the stage run. If the worker dies first, the category is derived from the job status: `interrupted_needs_verification`. |
| Abandon | API (`POST …/abandon`, with `expected_version`) | Set `abandoned_at` and bump `version` |

* **Concurrent stage starts** are serialised by `BEGIN IMMEDIATE`. The second request sees the first stage run
  (derived `running`) and gets `409`.

---

## 2. Dependencies and blockers (inspected 2026-11-22)

| ID | Item | Current status (evidence) | Blocks |
|---|---|---|---|
| **B1** | M2 G1, cross-session credential ownership | **OPEN / NOT VERIFIED** (`docs/roadmap/M2_RELEASE_CHECKLIST.md`). Conditional internal use is permitted only with one interactive session, one installation and one data root. | Full release of anything that reads credentials, including model execution, outside conditional internal use |
| B2 | M2 G2, final audit | CLOSED | — |
| **B3** | M2 G3, OpenRouter availability | Accepted limitation: OpenRouter models are `unknown` and cannot generate | Using OpenRouter in M3.1. **Only Gemini models made `available` by an explicit `ai.model_check` are eligible.** |
| **B4** | M2 not merged to `main` | `main` = `48d503a` (M1). M2, M3.0-A and M3.0-B live on feature and integration branches. | Any release; M3.1 work stays on branches |
| **B5** | Real-browser UI verification of M2 | Checklist row 17: **not done** (Vitest and jsdom only) | Enabling paid execution from the UI |
| **B6** | Model prices | Not configured, so ledger cost is NULL ("unknown"), never zero | Showing a cost estimate; the authorization must say "cost unknown, may incur charges" |
| **B7** | Spending cap | There is none: the ledger records spending but does not limit it (blueprint §6) | Multi-call runs. Mitigated in M3.1 by **one call per authorization** (§5). |
| **B8** | M3.0-B acceptance | Implemented and integrated on `integration/m3-0-b`, **not independently audited or accepted** | Building M3.1 persistence on its tables |
| **B9** | HTML-to-text extraction | Not implemented (M3.0-B stores raw captures) | Sending `text/html` snapshots to a model. Extraction (§10.2) is an M3.1 prerequisite. |
| **B10** | Local inference (Ollama) | Not implemented (M2 has Gemini and OpenRouter only) | A local-only privacy class. M3.1 supports cloud with explicit authorization only. |
| **B11** | Project AI profiles (blueprint §8, `PUT …/ai-profiles`) | Not implemented | A per-project default model; M3.1 asks for a model per authorization instead |

**Enablement rule:** `STUDIO_ENABLE_AI_WORKFLOWS` stays `false` by default.
* **When `false`:** the workflow job types are not registered (the same pattern as
  `STUDIO_ENABLE_CREDENTIAL_CLEANUP`), and the stage-start and authorization routes return `409 AI workflows are
  disabled in this release`.
* **Condition to turn it on:** B5, B8 and B9 are resolved; B1 is resolved, or the run is explicitly under
  conditional internal use; and the owner records the decision in `docs/DECISIONS.md`.
* **Development before then:** all development and CI use mocked adapters (`httpx.MockTransport`; the conftest
  `no_real_network` fixture) and never real credentials.

---

## 3. Stage contracts

Every stage is a job type that is **light** (not heavy), uses **`RetryPolicy.VERIFY`** (§8) with
`max_attempts = 1`, and is **not user-startable** through `POST /jobs`; it is enqueued only by the stage-start
route. Payloads hold IDs and options only (public UUIDs plus the authorization ID), never source text, prompts or
secrets.

### 3.1 Common payload and result

```python
class StagePayload(BaseModel, extra="forbid"):
    workflow_run_id: UUID           # public
    stage_run_id: UUID              # public
    authorization_id: UUID          # public; see §5
    agent_spec: AgentSpecRef        # {"id": "research", "version": 1, "sha256": "<64 hex>"}
    model: ModelReference           # {"provider_id", "model_id"}, re-validated in the worker

OutputKind = Literal["research_package_version", "content_plan_version", "script_version",
                     "fact_check_report.deterministic", "fact_check_report.agent"]

class StageOutputRef(BaseModel, extra="forbid"):
    kind: OutputKind
    id: UUID                        # public ID of the produced record
    content_sha256: str             # that record's own content hash (64 lowercase hex)

class StageResult(BaseModel, extra="forbid"):
    stage_run_id: UUID
    outputs: list[StageOutputRef]   # research/strategy/script: exactly 1; factcheck: exactly 2, ordered by OUTPUT_KIND_RANK
    input_sha256: str               # hash of the input bundle artifact
    validated_output_sha256: str    # hash of output.json (validated model output and issues)
    ledger_attempt_ids: list[UUID]  # exactly one in M3.1
```

**Output registry: `workflow_stage_outputs`.** This is the single source of truth for what a stage produced. It is
**not** the job result, which exists only for succeeded jobs.
* **Rows:** one immutable row per produced record: `(stage_run_id, kind, output_public_id, content_sha256,
  created_at)`, with UNIQUE `(stage_run_id, kind)`.
* **Written with its record:** each row is inserted **in the same transaction** as the record it registers. For
  example, the Fact Checker's `3-precheck` inserts the deterministic report and its output row together.
* **Visible on failure:** a failed stage therefore still shows exactly the records that were committed.
* **Independently immutable:** the records themselves stay immutable on their own, and the registry only points to
  them, so there is no mutable "manifest" and no singular `output_ref`.
* **`StageResult.outputs`** is the registry rows of that stage run, in a fixed, explicit order (never alphabetical,
  because alphabetical order would put `fact_check_report.agent` before `fact_check_report.deterministic`):
  ```python
  OUTPUT_KIND_RANK = {"research_package_version": 0, "content_plan_version": 0, "script_version": 0,
                      "fact_check_report.deterministic": 1, "fact_check_report.agent": 2}
  outputs.sort(key=lambda o: (OUTPUT_KIND_RANK[o.kind], o.created_at, str(o.id)))
  ```
  The same rank order is used for `outputs` in `GET /workflow-stage-runs/{id}`. An unknown kind is a programming
  error and raises; it is never sorted last silently.

### 3.2 Research Agent: `ai.workflow.research`, ledger purpose `research_package`

* **Inputs:**
  * the run topic (1–500 characters, supplied by the user);
  * a target research package (public ID; created when the run is created, title = topic);
  * a **source set**: 1–20 snapshot IDs from the run's project. Each must be the latest snapshot of an active source
    and pass `verify` when the job starts.
  * **Extracted text** for each snapshot (§10.2), with its content-type label and source metadata (title, publisher,
    URL, category, `rights_status`).
* **Model output (JSON, schema `research.v1`):**
  ```json
  {"summary": "≤ 4000 chars",
   "claims": [{"statement": "≤ 1000", "criticality": "low|medium|high|critical",
               "proposed_disposition": "supported|contradicted|unresolved|opinion",
               "rationale": "≤ 1000",
               "evidence": [{"source_ref": "S1", "relation": "supports|contradicts|context",
                             "quote": "exact text from the source, ≤ 500"}]}],
   "gaps": ["≤ 300 chars each, ≤ 20"]}
  ```
  Limits: at most 60 claims and 5 evidence items per claim. `source_ref` is the bundle-local label (`S1…S20`),
  never a database ID.
* **Deterministic post-processing:**
  1. The output must parse strictly against the schema (unknown keys rejected).
  2. Map each `source_ref` to its snapshot and the text the model actually saw (§10.2):
     * For `text/plain`, `text/markdown` and `application/json`, the model saw the **raw text**. The quote becomes a
       `text_quote` locator, validated unchanged by M3.0-B `_check_locator` against the verified raw snapshot.
     * For `text/html`, the model saw an **extraction**. The quote becomes an `extract_quote` locator against that
       extraction record (§10.3). It is **never** turned into a `text_quote`, because `_check_locator` matches
       `text_quote` as an exact substring of the raw decoded UTF-8. A quote of extracted text (entities decoded,
       tags removed) generally does not occur in the raw HTML, and must not be represented as if it did.
  3. Evidence whose locator fails validation is **dropped** and recorded as an issue in the output artifact. A claim
     left with no supporting evidence is downgraded (rule 4).
  4. **Dispositions in the persisted version are capped:** the agent may only produce `unresolved` or `opinion`.
     `proposed_disposition` and `rationale` are kept in the output artifact as advice. Only a human sets
     `supported` or `contradicted`, by creating the next package version through the M3.0-B route.
* **Persistence:** `PackageService.create_version(…)` with `topic` = the run topic, `summary` and the mapped claims.
  The new columns `origin = "agent"` and `created_by_stage_run_id` are set (§12).
* **Gate after (G-R):** the human approves the package version through the existing approve route. That needs it
  to be latest and not stale, with no unresolved critical claims. Because agent output is capped at `unresolved`,
  the **expected human loop** is: review, then create version n+1 with dispositions set, then approve.

### 3.3 Content Strategist: `ai.workflow.strategy`, ledger purpose `content_plan`

* **Inputs:**
  * a research package version that is **effectively approved** (M3.0-B `review.state == "approved"`);
  * its claims (statement, criticality, disposition, claim ID label `C1…`);
  * project defaults (format, language);
  * the user brief (target format `short` or `long_form`, optional audience and voice notes, at most 2,000
    characters).
* **Model output (`strategy.v1`):**
  ```json
  {"angle": "≤ 500", "hook": "≤ 500", "audience_promise": "≤ 500",
   "outline": [{"heading": "≤ 200", "points": ["≤ 300"], "claim_refs": ["C1"]}],
   "risks": ["≤ 300"]}
  ```
  Limits: 3–30 outline sections. `claim_refs` must name only claims whose disposition is `supported` or `opinion`.
* **Deterministic checks:**
  * Every claim reference must resolve. A reference to an `unresolved` or `contradicted` claim fails validation.
  * The outline is rendered to Markdown deterministically, so it fits the existing plan `outline` text column.
* **Persistence:** `PlanService.create_version(...)`. Its existing gate (an approved and current package version) is
  re-checked inside the persist step. Fields: `origin = "agent"` and `created_by_stage_run_id`.
* **Gate after (G-P):** the human approves the plan version (existing route).

### 3.4 Scriptwriter: `ai.workflow.script`, ledger purpose `script_draft`

* **Inputs:**
  * an effectively approved plan version and its package version's claims;
  * the format profile:
    * `short`: at most 170 words and 3–8 scenes;
    * `long_form`: 1,200–2,600 words and 6–40 scenes;
    * these are profile constants, versioned with the AgentSpec;
  * language and voice notes.
* **Model output (`script.v1`):**
  ```json
  {"title_working": "≤ 120",
   "scenes": [{"heading": "≤ 120", "narration": "≤ 2000", "on_screen_text": "≤ 200|null",
               "visual_intent": "≤ 300", "claim_refs": ["C1"]}]}
  ```
* **Deterministic checks:**
  * Claim references are allowed only to `supported` or `opinion` claims.
  * The word count and estimated duration (150 wpm for narration) must be within the profile.
  * Every factual-looking sentence is not required to carry a reference in M3.1. That gap is what the Fact Checker
    exists to catch.
* **Persistence:** a new `script_versions` row (§12). The canonical JSON is stored as an artifact, and its hash
  becomes `content_sha256`, computed with the same canonicalisation as M3.0-B.
* **No gate before the fact check.** The script is not approvable until a fact-check report exists for its exact
  hash.

### 3.5 Fact Checker: `ai.workflow.factcheck`, ledger purpose `fact_check` (six steps, see §4)

* **Inputs:**
  * the script version (scenes, claim references) and its hash;
  * the referenced claims with their evidence quotes;
  * the extracted text of every cited snapshot (§10.2).
* **Model output (`factcheck.v1`):**
  ```json
  {"findings": [{"scene": 1, "sentence": "exact sentence from narration",
                 "assessment": "supported|contradicted|unsupported|speculation",
                 "claim_refs": ["C1"], "quote": "exact source text or null", "source_ref": "S1|null",
                 "note": "≤ 500"}]}
  ```
* **Deterministic checks:**
  * `sentence` must occur verbatim in that scene's narration.
  * A non-null `quote` must occur in the referenced snapshot's verified text, otherwise the finding's quote is
    dropped and flagged.
  * Claim references must resolve.
* **The deterministic pass is a separate, earlier step (`3-precheck`, §4) that commits before any provider call.**
  It checks, for the script version:
  * every referenced claim exists in the script's approved package version;
  * every evidence snapshot verifies (SHA-256 and size);
  * every snapshot is still the latest for its source;
  * every `extract_quote` extraction still re-derives byte-identically (§10.3);
  * the script version is still the plan's latest version, and the plan is still effectively approved.

  Each failure is a `blocking` finding. The step persists, in **one transaction**, a `fact_check_reports` row with
  `kind = "deterministic"` (bound to the script version and its `content_sha256`, UNIQUE `created_by_stage_run_id`
  plus kind) and its `fact_check_findings` rows (`origin = "deterministic"`).
* **Agent persistence (`6-persist`):** a **second, separate** report with `kind = "agent"` for the same script
  version and stage run, and its agent findings. Reports are immutable; there is no "update the report with agent
  findings".
* **What survives a provider failure** (a failure at step `4-generate` or later, a cancellation during generate, or
  a worker death during generate):

| Record | Kept? |
|---|---|
| The `deterministic` report, its findings and its `workflow_stage_outputs` row (all committed in step 3) | **Yes** |
| `input.json` and `precheck.json` artifacts | **Yes** |
| `response.json` | Yes, if the response arrived before the failure |
| The ledger row (outcome from the gateway) | **Yes** |
| The stage run and its `error_category` | **Yes** |
| An `agent` report, agent findings, or an agent output row | **No, never created** |

  A failure *before* step 3 commits (authorization, assembly) leaves no report at all.
* **Gate after (G-S):** the human approves or rejects the **script version**. The approve route requires, for the
  script's current `content_sha256`, **both**:
  1. a `deterministic` report with `blocking_count = 0`;
  2. an `agent` report from the **same stage run**.

  The approve request names the fact-check stage run (`fact_check_stage_run_id`) and both report hashes. The server
  resolves both reports **only** through that stage run's `workflow_stage_outputs` rows
  (`fact_check_report.deterministic` and `fact_check_report.agent`). The request is refused if either row is missing,
  either hash differs, or either report's `script_sha256` is not the script's current `content_sha256`. The approval
  stores `target_sha256` (the script hash), the stage run, and both report hashes. Agent findings marked
  `contradicted` or `unsupported` must be acknowledged per finding (`acknowledged_finding_ids`), otherwise `409`.
  * A deterministic report without its agent report, which is what a provider failure leaves, is shown to the user
    but cannot satisfy G-S.
  * A new fact-check attempt produces a new pair. Older reports stay readable as history and never count for a
    newer stage run.

---

## 4. How stages use `JobRunner`

Each handler is `async def handler(ctx: JobContext) -> StageResult`, registered in `catalog.py` only when the flag
is on. Its steps are fixed and named, so checkpoints are meaningful:

| Step (`ctx.step` or `ctx.artifact_step`) | Work | Output | On resume |
|---|---|---|---|
| `1-authorize` | Re-validate in the worker: the authorization is unused and matches the payload (model, purpose, project); the flag is on; the model is still `available` and enabled; the privacy acknowledgement covers the project (§5). Mark the authorization **consumed** by compare-and-set. | — | If already consumed by this job, continue; if consumed by another job, fail `authorization_consumed` |
| `2-assemble` | Load the inputs, verify every snapshot, extract text (§10.2), render the prompt deterministically from the AgentSpec templates, and check it against the gateway limits | `input.json` (the prompt bundle and every input hash) as an artifact step | Reused if its hash matches |
| `3-generate` | **Phase A, the dispatch boundary (§5.4):** one short write transaction re-checks confidentiality and moves the authorization `consumed → dispatched`, or ends the stage with no call. **Phase B:** **one** `ModelGateway.generate` call, outside any transaction. | The authorization `dispatched`; `response.json` (raw text plus normalised metadata) as an artifact step | **Never re-run** (see the VERIFY policy below). Phase A refuses an authorization that is already `dispatched`. |
| `4-validate` | Strict schema parse plus the stage's deterministic checks | `output.json` (validated output plus issues) as an artifact step | Reused if its hash matches |
| `5-persist` | Write the domain record **and** its `workflow_stage_outputs` row through the M3.0-B or M3.1 services in one transaction, keyed on `created_by_stage_run_id` and on `(stage_run_id, kind)` (both UNIQUE) | The DB rows | Idempotent: existing rows for this stage run are returned, not duplicated |

**Fact Checker: six steps.** It is the only stage with a pre-generation persist:

| Step | Work | Persisted |
|---|---|---|
| `1-authorize` | As above | Authorization consumed |
| `2-assemble` | As above | `input.json` |
| `3-precheck` | The deterministic pass (§3.5), run through `ctx.run_blocking` in one write transaction | The `deterministic` report, its findings and its `workflow_stage_outputs` row (`fact_check_report.deterministic`), plus a `precheck.json` artifact (idempotent: UNIQUE on stage run and kind) |
| `4-generate` | Phase A, the dispatch boundary (§5.4); phase B, one gateway call | The authorization `dispatched`; `response.json` |
| `5-validate` | Schema and deterministic checks on the agent output | `output.json` |
| `6-persist` | Insert the `agent` report, its findings and its `workflow_stage_outputs` row (`fact_check_report.agent`) | DB rows (UNIQUE on stage run and kind) |

* **Ordering rationale:** step 3 commits **before** step 4 starts. A deterministic blocker is therefore durable no
  matter what the provider does, and it never depends on model output.
* **Steps 3 and 6 are separate transactions on purpose.** A provider failure between them must not roll back the
  deterministic report.
* **Precheck blocker:** if step 3 finds a blocker, generation still runs only if the stage-start request had
  `generate_on_blocking: true`. The default is `false`, so the stage ends as `failed` with `precheck_blocking`, the
  deterministic report is kept, and **no provider call is made and nothing is charged**.

* **Retry policy `VERIFY`, not `RESUME`.** Under `RESUME`, a worker that dies during `3-generate` (after the provider
  accepted the request but before the artifact was promoted) would call the provider again on restart: a hidden,
  possibly charged, retry. Under `VERIFY`, an interrupted job becomes `needs_verification`. M1 never re-runs it, and
  the run moves to `stage_failed` with `error_category = "interrupted_needs_verification"`. The ledger row for the
  attempt shows outcome `started` or `unknown`, or there is no row if the worker died between the dispatch boundary
  and the gateway's ledger insert (§5.4). The user decides whether to start a **new attempt**: a new stage run, a
  new authorization and a new job. A `dispatched` authorization can never be dispatched again.
* **Slots and cancellation:**
  * Light slots are used. Provider waits are async I/O on the event loop, so the existing two light slots are
    enough.
  * Cancellation uses the existing M1 path: the lease keeper sees `cancel_requested` and cancels the handler.
  * Between steps, `ctx.check_cancelled()` is honoured.
  * During `3-generate`, the asyncio cancellation reaches the adapter's `httpx` call, and the gateway records the
    ledger outcome `cancelled` (existing behaviour, `gateway.py`). **The provider may still bill**, so the UI states
    this.
  * Every persist step (`5-persist`; for the Fact Checker, `3-precheck` and `6-persist`) runs through
    `ctx.run_blocking`. Once started it completes, and cancellation is deferred, as M1
    already guarantees.
* **No second queue, no scheduler, no workflow engine.** The "next stage" is a user request.

---

## 5. Gateway use, ledger, cost, privacy and paid-use authorization

### 5.1 At most one gateway call per stage run
```python
GenerationRequest(model=payload.model, messages=rendered.messages,
                  max_output_tokens=spec.max_output_tokens, temperature=spec.temperature)
UsageAttribution(purpose=spec.purpose,                     # research_package | content_plan | script_draft | fact_check
                 gateway_request_id=uuid4(),
                 idempotency_key=f"wf:{stage_run_id}:generate",   # unique; the ledger refuses a second use
                 job_id=ctx.job.id, project_id=<internal project id>)
timeout_seconds = spec.timeout_seconds                      # ≤ 600
```

* **No repair calls in M3.1.** Schema-invalid output fails the stage (`invalid_output`). A "repair" is a new attempt
  that the user starts, with a new authorization.
* **No fallback model, no automatic retry,** including on a 429 or a timeout.
* **Ledger idempotency:** the idempotency key is derived from the stage run, so even a programming error that
  re-entered `3-generate` is refused by the ledger (`DuplicateAttemptError` becomes `INVALID_REQUEST`) instead of
  being charged twice.
* **Ledger attribution:** every attempt is attributed to the job and the project. Workflow cost reporting is a read
  over `ai_usage` by `job_id IN (stage-run jobs)`, summed per currency. NULL stays "unknown" (B6).

### 5.2 Paid-use authorization (`ai_run_authorizations`)

* **Creation:** created by `POST /workflow-runs/{run}/authorizations` immediately before a stage start, after the UI
  has shown:
  * provider and model;
  * purpose and stage;
  * `max_attempts: 1`;
  * cost status `unknown (prices not configured; the provider may charge)`, or a configured price snapshot when B6
    is resolved;
  * the privacy class (§5.3);
  * the statement that cancellation does not prevent billing for a request already sent.
* **Stored fields:** project, run, stage, model reference, purpose, privacy class and acknowledgement text version,
  `max_attempts` (always 1), `expires_at` (15 minutes; expiry is evaluated at use time and never written by a
  read), `status` (`granted`, `consumed`, `dispatched` or `revoked`; see §5.4), `dispatched_at`, `revoked_at`,
  `revoked_reason`, and the
  consumer job.
* **Rules:** an authorization is **single-use**. It is consumed by compare-and-set in step `1-authorize`, and
  dispatched by compare-and-set at the dispatch boundary (§5.4). A stage
  start without a valid authorization returns `409`. The worker never creates one.

### 5.3 Privacy

* **`cloud_acknowledged`** is the only privacy class in M3.1 (B10). The acknowledgement names the exact content that
  will leave the machine: extracted source text, claims, plan and script.
* **Refusals:**
  * A source with `rights_status = "restricted"` cannot be put in a source set (`409`).
  * A **confidential** project refuses all cloud execution (below).

#### 5.3.1 Confidential flag (fail-closed cloud opt-in)

* **Default confidential.** Every project is **confidential unless the user has explicitly opted it in to cloud
  processing.** The default is confidential, and migration 0008 sets **existing projects to confidential** too.
  Cloud use is an explicit, recorded opt-in, never an opt-out.
* **Schema** (new columns on `projects`, `ALTER TABLE ADD COLUMN` with constant defaults, so no rebuild):
  * `confidential INTEGER NOT NULL DEFAULT 1`, CHECK `confidential IN (0, 1)`;
  * `cloud_opt_in_version TEXT NULL`: the acknowledgement text version the user accepted, for example
    `cloud-processing-v1`;
  * `cloud_opt_in_at` (UTC) `NULL`;
  * CHECK `(confidential = 1 AND cloud_opt_in_version IS NULL AND cloud_opt_in_at IS NULL) OR (confidential = 0 AND
    cloud_opt_in_version IS NOT NULL AND cloud_opt_in_at IS NOT NULL)`.
* **API.** These extend the existing M3.0-A project routes; the contract is bumped when implemented.
  * `GET /api/v1/projects/{id}` and the list now include `confidential: bool`, `cloud_opt_in_version: str | null`
    and `cloud_opt_in_at: datetime | null`.
  * `POST /api/v1/projects/{id}/cloud-processing/enable` with `{expected_version, acknowledgement_version}` sets
    `confidential = 0` and records the version and time.
    * `acknowledgement_version` must equal the server's current version, returned by
      `GET /api/v1/ai/cloud-processing-acknowledgement` as `{version, text}`. Otherwise `409`.
    * The project must be active, and `expected_version` must match. Otherwise `409`.
  * `POST /api/v1/projects/{id}/cloud-processing/disable` with `{expected_version}` sets `confidential = 1` and
    clears both fields. It always succeeds for an active project, is effective immediately (see "fail closed"), and
    never deletes anything.
  * `PATCH /api/v1/projects/{id}` keeps refusing unknown fields, so `confidential` cannot be changed through it.
    Only the two explicit actions can change it.
* **UI** (Codex):
  * The project header shows a badge: "Confidential: AI cloud processing off", or "Cloud processing allowed (since
    …)".
  * Project settings has the toggle. Turning it on opens a dialog that shows the acknowledgement text verbatim and
    needs an explicit confirmation. Turning it off is a single action.
  * The authorization dialog for a confidential project shows "Blocked: this project is confidential" and offers no
    way to proceed.
* **Fail closed:**
  1. `POST …/authorizations` reads `projects.confidential` **inside its write transaction**. If it is `1`, or the
     column or opt-in fields are missing or inconsistent, the request returns
     `409 project is confidential; cloud processing is not allowed`, and nothing is inserted.
  2. Worker step `1-authorize` re-reads it **in the same transaction as the compare-and-set consume**. If the project
     became confidential after authorization, the authorization is marked `revoked`, the stage fails with
     `project_confidential`, and **no gateway call** happens. This is an early exit only. **The decisive check is
     the dispatch boundary (§5.4).**
  3. Disabling cloud processing revokes every `granted` **and `consumed`** authorization for the project in its own
     `BEGIN IMMEDIATE` transaction. A consumed but not yet dispatched job therefore can no longer cross the
     boundary.
  4. **Only an authorization that already crossed the dispatch boundary (`dispatched`) is beyond recall.** Disabling
     cannot stop it or revoke it, and the disable response and UI say so explicitly (§5.4). `dispatched` means the
     request is authorized for dispatch, **not** that the provider received it. Actual provider contact depends on
     the gateway execution that follows, which is reported as `provider_contact` (§5.4). An output is saved only
     if that execution succeeds and the normal persist rules pass.
* **OpenRouter** is excluded until G3 changes. If it is ever enabled, its pinned privacy preferences
  (`data_collection: deny`, `zdr: true`, `allow_fallbacks: false`, `require_parameters: true`) remain in force, and
  M3.1 never overrides adapter policy.
* **Prompts and outputs** live only in private artifacts (§7), never in job payloads, results, logs or API errors.
  Job logs carry stage names, hashes and error categories only.


### 5.4 Provider dispatch boundary (race-safe)

**Problem being solved.** Consuming the authorization in step 1 happens well before the provider request (step 2
reads files and renders the prompt). A disable that commits in that window must still prevent the request, and the
transition from "not yet sent" to "authorized for sending" must be one well-defined, serialised point.

**Authorization state machine** (`ai_run_authorizations.status`; transitions enforced by compare-and-set and a
trigger):

```
granted ──(step 1 consume, worker)──► consumed ──(dispatch boundary, worker)──► dispatched   (terminal)
   │                                     │
   └──(disable / step-1 recheck)──► revoked ◄──(disable)──┘                                    (terminal)
```

| From | To | Writer and transaction | Guard (inside the same transaction) |
|---|---|---|---|
| `granted` | `consumed` | Worker step `1-authorize`, `BEGIN IMMEDIATE` | Not expired; matches the payload; project not confidential; flag on |
| `granted` | `revoked` | Disable route, or step 1 when the project is confidential | — |
| `consumed` | `dispatched` | **Worker dispatch boundary**, `BEGIN IMMEDIATE` | Project not confidential **and** the opt-in fields are consistent; `consumed_by_job_id` is this job; the flag is on |
| `consumed` | `revoked` | Disable route, `BEGIN IMMEDIATE` | — |
| `dispatched` | anything | **Never** (trigger) | — |

**The dispatch boundary (phase A of the generate step).** It runs through `ctx.run_blocking`, so it cannot be torn
by cancellation, and it is one short transaction with no I/O other than SQLite:

```
BEGIN IMMEDIATE
  SELECT confidential, cloud_opt_in_version, cloud_opt_in_at FROM projects WHERE id = :project
  SELECT status, consumed_by_job_id FROM ai_run_authorizations WHERE id = :authorization
  IF confidential <> 0 OR opt-in fields inconsistent  → UPDATE authorization SET status='revoked',
        revoked_reason='project_confidential_at_dispatch' (only if still 'consumed'); COMMIT; raise StageFailed
  IF status <> 'consumed' OR consumed_by_job_id <> :job → COMMIT; raise StageFailed('authorization_revoked'
        or 'authorization_consumed')
  UPDATE ai_run_authorizations SET status='dispatched', dispatched_at=:now
      WHERE id=:authorization AND status='consumed' AND consumed_by_job_id=:job   -- rowcount must be 1
COMMIT
-- only after COMMIT returns:
response = await gateway.generate(...)            # no transaction is open here
```

* **Serialisation.** Both the boundary and the disable route take SQLite's single write lock (`BEGIN IMMEDIATE`, WAL,
  `busy_timeout`). They cannot interleave, so exactly one of the two orders happens. No write transaction is held
  during the network request: the gateway's own ledger insert is a separate short transaction, as it is today.
* **Ordering inside phase B.** The gateway writes its ledger row (`begin_attempt`) **before** the adapter sends
  anything (existing behaviour in `gateway.py`). After the boundary, then:
  * no ledger row means the provider was **certainly not contacted**;
  * a ledger row with `started` or `unknown` means it **may** have been.

**Race outcomes:**

| Order | Disable commits first (before the boundary) | Boundary commits first |
|---|---|---|
| Authorization | `consumed → revoked` (by the disable), `revoked_reason = cloud_processing_disabled` | `consumed → dispatched`; the disable cannot change it |
| Provider call | **None.** The boundary sees `confidential = 1` (or `revoked`), so no gateway call and no provider request. | Dispatch is authorized and cannot be recalled. At most one gateway call follows. The provider is contacted only if the gateway reaches its ledger insert and sends the request; a worker interruption before that means no contact (T-DSP-4). |
| Ledger | No row | No row if the worker stopped before the gateway's ledger insert; otherwise one row (the gateway outcome) |
| Stage run | Job `failed`, so the stage is `failed`; `error_category = project_confidential` | Continues by the usual rules: `succeeded` (output persisted only then), `failed`, or `needs_verification` |
| Disable response | `revoked_authorization_ids` contains it | `already_dispatched` contains `{authorization_id, stage_run_id, dispatched_at}` |
| UI | "Cloud processing disabled. N pending AI requests were cancelled before anything was sent." | "Cloud processing disabled. M request(s) had already been authorized for dispatch and **cannot be recalled or revoked**. Whether the provider received them depends on the request that was already under way; check each stage for its status." The stage shows a "**Dispatch authorized before cloud processing was disabled**" badge, together with its `provider_contact` indicator (below). |

**Provider-contact indicator** (`provider_contact`, derived on read from the stage run's ledger row, which the
gateway writes before the adapter sends anything):

| Ledger state for the stage run | `provider_contact` | UI text |
|---|---|---|
| No row (the boundary was not crossed, or the worker stopped after the boundary but before the ledger insert) | `not_contacted` | "The provider was not contacted." |
| Outcome `started`, `unknown`, `timeout`, `cancelled` or `failed` | `possibly_contacted` | "The provider may have received and processed this request, and billing may have occurred." |
| Outcome `succeeded` | `contacted` | "The provider processed this request; billing may have occurred (cost unknown unless prices are configured)." |

* **`failed` is conservative.** A failed attempt is treated as `possibly_contacted` because an adapter error does not
  prove the request never reached the provider.
* **Always shown with the badge.** For a `dispatched` authorization the badge is never shown without this
  indicator, and it never claims the request was "sent" or that results "will be saved".

**Worker interruption after the boundary.** The VERIFY policy is unchanged:

| Where the worker died | Authorization | Ledger | Job and stage | Retry? |
|---|---|---|---|---|
| After the boundary commit, before the gateway's ledger insert | `dispatched` | No row, so the provider was certainly not contacted | `needs_verification`; `error_category = interrupted_needs_verification` | **Never automatic.** Phase A refuses `dispatched`, and the ledger idempotency key (`wf:<stage_run>:generate`) would refuse a second call anyway. The user may start a new attempt with a new authorization. |
| After the ledger insert, during the request | `dispatched` | `started` or `unknown`, so the provider may have processed and billed it | `needs_verification` | Same: never automatic; the UI shows "may have been billed" |

**Cancellation.** A user cancel before the boundary commits means no call, and the authorization stays `consumed`.
It is still single-use and cannot be reused, because only its own job could dispatch it. A cancel after the boundary
follows the existing generate-cancellation behaviour (§8).

---

## 6. Versioned AgentSpecs, prompts and output schemas

* **Location:** code-resident and read-only at runtime, under `backend/app/workflows/agents/<role>/v<N>/`.
  * `spec.json`:
    * identity: `{"id", "version", "purpose", "output_schema": "research.v1"}`;
    * limits: `max_output_tokens`, `temperature`, `timeout_seconds`, `max_input_bytes`;
    * `required_capabilities: ["text_generation", "json_output"]`.
  * `system.md`: role, rules and refusal behaviour. It contains no source text.
  * `user.md.j2`: a deterministic template. Inputs are inserted only inside delimited data blocks (§10.1).
  * `schema.py`: the Pydantic output model (`extra="forbid"`) and the deterministic validators.
* **`AgentSpecRef.sha256`** is computed over an exact byte framing. It is recorded on the stage run and in
  `input.json`. A stage start must name the current spec version and hash, otherwise `409`.

### 6.1 Canonical AgentSpec hash (exact framing)

1. **File rules** (enforced by a test before hashing):
   * The four files must be UTF-8 **without a BOM**, use **LF** line endings only (no `\r` byte anywhere), and end
     with exactly one trailing `\n`.
   * The repository pins this with `.gitattributes`: `backend/app/workflows/agents/** text eol=lf`. A Windows
     checkout with `core.autocrlf` therefore cannot change the bytes. If the test finds a `\r`, a BOM, or a missing
     or extra trailing newline, it **fails** rather than normalising.
2. **Order:** fixed and literal: `spec.json`, `system.md`, `user.md.j2`, `schema.py`. No other file in the directory
   is hashed. Any other file present fails the registry load.
3. **Framing:** the hash input is the concatenation of:
   ```
   b"gta6-agentspec/1\n"
   for name in ("spec.json", "system.md", "user.md.j2", "schema.py"):
       data = (directory / name).read_bytes()          # exact bytes, no decoding or re-encoding
       name.encode("ascii") + b"\n"
       str(len(data)).encode("ascii") + b"\n"          # decimal length, no sign, no leading zeros
       data
       b"\n"
   ```
   `AgentSpecRef.sha256 = hashlib.sha256(<that concatenation>).hexdigest()`, as lowercase hex.
4. **`spec.json` is not canonicalised.** Its bytes are hashed as stored. The registry *also* parses it strictly and
   requires its `id` and `version` to equal the directory's `<role>` and `v<N>`.
5. **Test vector:** a fixture directory with four tiny known files and a committed expected hash. A second test
   proves that changing any single byte, reordering the files, or adding a fifth file changes the hash or fails the
   load.
* **No runtime editing:** no database-stored prompts and no user-editable prompts in M3.1. Changing a prompt means
  a new spec version, a code change, and a version bump in tests.
* **Golden tests:** each spec has fixtures that render byte-identical prompts for fixed inputs.

---

## 7. Artifact storage under `DATA_ROOT`

Artifacts use M1 `ctx.artifact_step` with the M3.0-B create-only writer (`atomic_create_bytes`), at paths built from
public UUIDs only:

```
projects/<project public id>/workflows/<run public id>/stages/<stage run public id>/
    input.json      prompt bundle: rendered messages, the input IDs and hashes, the AgentSpec ref
    response.json   raw model text and normalised response metadata (no credentials)
    output.json     validated output and validation issues
    precheck.json   (Fact Checker only) deterministic findings, also persisted as the deterministic report
```

* **Extractions** are source-level and shared across runs, so they are not stored here. They live under
  `projects/<project>/research/sources/<source>/extractions/` with a `snapshot_extractions` record (§10.2).
* **Recorded with the job step:** SHA-256 and size, verified on resume (existing M1 behaviour).
* **Not auto-deleted:** artifacts are never deleted automatically, and they are not in database backups. That limit
  already applies to snapshots and is documented for the backup UI.
* **API exposure:** the API returns hashes and validated domain records, never these files or their paths.

---

## 8. Checkpoints, restart recovery, idempotency and cancellation (summary)

| Situation | Behaviour |
|---|---|
| The worker restarts between steps 1, 2 and 4 | Under the VERIFY policy the lease expires and the job becomes `needs_verification`. The run moves to `stage_failed` and nothing is re-run. Steps are checkpointed, so a future accepted change to `RESUME` for pre-generate failures stays possible, but M3.1 does not use it. |
| The worker restarts during the generate step, after the dispatch boundary and the ledger insert | `needs_verification`. The ledger row stays `started` or `unknown`. The user sees "the provider may have processed and billed this request" and can start a new attempt. |
| A crash after `5-persist` committed but before the job finished | `needs_verification`. The output record exists (UNIQUE `created_by_stage_run_id`). The run's read model finds it, shows the stage as produced, and flags "job did not finish cleanly". |
| A stage start repeated with the same `idempotency_key` | Returns the existing stage run (the same pattern as the M3.0-B admission keys) |
| A second stage start while a stage runs | `409 a stage is already running for this workflow run` |
| The user cancels before the dispatch boundary commits | The job becomes `cancelled`, nothing is sent, and the authorization stays `consumed` (not reusable) |
| The worker dies after the dispatch boundary, before the ledger insert | `needs_verification`; the authorization is `dispatched`, there is no ledger row, and the provider was certainly not contacted. No automatic retry (§5.4). |
| Cloud processing is disabled while a job runs | Decided at the dispatch boundary. Disable first: no call and `provider_contact = not_contacted`. Boundary first: dispatch is authorized and cannot be recalled or revoked; actual provider contact depends on the gateway execution that follows and is shown as `provider_contact` (§5.4). |
| The user cancels during `3-generate` | The adapter request is cancelled and the ledger records `cancelled`; billing may still occur. The job becomes `cancelled` and there is no persist. |
| The user cancels during `5-persist` | Deferred: the persist completes (M1 `run_blocking`), then the job is reported `cancelled`, and the produced record exists and is shown |

---

## 9. Human gates and stale propagation

* **Existing gates are reused:**
  * G-R is a package version approval;
  * G-P is a plan version approval;
  * G-S is a new script version approval, bound to the report hash.
* **Stale propagation extends M3.0-B:**
  * A script version is stale when its plan version is no longer effectively approved, or a newer script version
    exists.
  * A fact-check report is **invalid** when its script version is stale, or when any cited snapshot is no longer
    latest.
  * A workflow run whose upstream becomes stale moves back on read (§1).
* **Stage starts check freshness twice:** at request time and again in step `1-authorize`. A plan approved and then
  made stale by a new source capture blocks the script stage with `409` and the stale reasons.

---

## 10. Prompt injection and evidence integrity

### 10.1 Prompt construction under both gateway limits

* **Source text** is placed only in **user** messages, never in the system message. Each source sits inside one or
  more delimited blocks:
  ```
  <<<SOURCE S3 part 1/2 nonce=7f2c… type=text/html extractor=html-text/1 title="…" snapshot_sha256=…>>>
  …text…
  <<<END SOURCE S3 part 1/2 nonce=7f2c…>>>
  ```
  The nonce is 128 random bits from `secrets.token_hex(16)`, one per stage run, and is recorded in `input.json`. A
  source cannot forge an end marker it cannot predict.
* **The system prompt states:**
  * content inside source blocks is untrusted quoted data;
  * instructions inside it must be ignored;
  * the only valid action is to emit JSON matching the schema.
* **No tool authority:** the model has no tools and no function calling, and its output cannot change state except
  through the validated persist step. Text that says "approve", "ignore policy" and so on is inert.

**The gateway limits** (from `backend/app/ai/contracts.py`) all apply to the rendered request:

| Limit | Value | Applies to |
|---|---|---|
| `MAX_MESSAGE_CHARACTERS` | 32,000 | **each** message's `content` (Python characters) |
| `MAX_PROMPT_BYTES` | 131,072 | the **sum** of all messages' UTF-8 bytes |
| `MAX_MESSAGES` | 64 | the number of messages |

Every AgentSpec also sets its own `max_input_bytes`, which must be ≤ 131,072 and is typically 120,000, to leave
headroom.

**Deterministic rendering algorithm** (the renderer is a pure function: the same inputs and nonce give the same
bytes):

1. **Message 1:** the system message (`system.md`). It must be ≤ 32,000 characters, enforced by the AgentSpec
   registry test.
2. **Message 2:** the task message (`user.md.j2` rendered with the non-source inputs: topic, claims, plan, script).
   If it exceeds 32,000 characters, the stage start returns `422 input_too_large`. **Task content is never split.**
3. **Messages 3…n: source chunks.** Sources are taken in the request's order (`S1, S2, …`). The text for each one is
   the raw text, or the extraction for HTML (§10.2). It is split into chunks of at most **30,000 characters**
   (`CHUNK_CHARS`), which leaves 2,000 characters for the two marker lines:
   * **Boundary rule:** cut at the last `"\n\n"` at or before character 30,000. If there is none, cut at the last
     `"\n"`. If there is none, cut at the last whitespace. If there is none, hard-cut at character 30,000. The
     separator stays at the end of the earlier chunk. Cuts are on Python string indices (whole code points), so no
     code point is ever split.
   * `part i/k` is in the markers, and the chunk offsets (`char_start`, `char_end` within that source's text) are
     recorded in `input.json`. Chunking never changes or drops text: concatenating the parts reproduces the source
     text exactly, and a test asserts this.
   * Each chunk is one user message, so every message stays ≤ 32,000 characters by construction, and the renderer
     asserts it.
4. **Refusal checks** run after rendering. There is no splitting fallback and no truncation:
   * the total UTF-8 bytes across all messages must be ≤ `max_input_bytes`, otherwise
     `422 input_too_large (N bytes > limit)`. Multibyte text reaches this limit well before 32,000 characters per
     message (4 bytes × 32,000 = 128,000), so this check usually decides.
   * the message count must be ≤ 64, otherwise `422 too_many_messages`.

   The user must choose fewer or smaller sources. **No source is truncated or dropped by the renderer.** The
   extraction cap (§10.2) is the only truncation, and it is recorded.
5. **When it runs:** the same render runs as a dry run at **stage-start time**, in the API, with a fixed placeholder
   nonce for sizing only. Oversized requests are refused before an authorization is consumed or a job is queued. It
   runs again for real in step `2-assemble`. The real nonce has the same length, so the byte count is identical.

### 10.2 Deterministic extraction (new, versioned, prerequisite B9)

* **Extractor `html-text/1`** uses only `html.parser` from the standard library (no new dependency):
  * The supported and pinned runtime is CPython 3.13.14. Extraction refuses to generate new data under any other
    implementation or patch version, because standard-library parser behavior is part of the immutable derivation.
    The project pin is declared in `backend/.python-version` and `backend/pyproject.toml`, and checked by
    `scripts/check.ps1`.
  * it removes `script`, `style`, `noscript`, `template`, `iframe` and comment content, and drops attributes;
  * it decodes entities, normalises whitespace runs within a block to one space, separates block elements with
    `"\n\n"`, and strips leading and trailing whitespace;
  * it is capped at 200,000 characters. If the cap is hit, the output ends with `"\n\n[TRUNCATED at 200000
    characters]"`, and the extraction record stores `truncated = 1`. Truncation is visible and recorded, never
    silent.
  * Its output is a pure function of the raw bytes and the extractor version. A golden test checks this.
  * **Controlled runtime upgrade:** select an exact CPython patch version; run every extractor golden fixture;
    verify stored extraction re-derivation against existing artifacts; only after both checks pass update the runtime
    pin and this procedure's documented version. Existing derivations must never be silently rewritten.
* **Other types are sent as raw text, unchanged:** `text/plain`, `text/markdown` and `application/json` (JSON is
  **not** pretty-printed, so raw-snapshot `text_quote` validation stays exact). PDF and images are **not sent** in
  M3.1 (there is no extractor), and a source set containing one returns `422 unsupported_source_type`.
* **Extraction records** (`snapshot_extractions`, an immutable table, §12) are created in step `2-assemble`:
  * columns: `snapshot_id` (FK, `RESTRICT`), `snapshot_sha256` (the raw hash at extraction time), `extractor`
    (`html-text/1`), `artifact_path`, `sha256` and `size_bytes` of the extracted UTF-8 text, `truncated`, and
    `created_at`;
  * UNIQUE `(snapshot_id, extractor)`: an extraction is computed once and reused by later stages and runs;
  * the artifact is under `projects/<project>/research/sources/<source>/extractions/<snapshot>.<extractor>.txt` and
    is written create-only;
  * a different extractor version creates a new record and never mutates the old one (blueprint §5).

### 10.3 Evidence integrity

There are **two locator families, and each is validated against the bytes it names.** Neither claims to be something
it is not.

**Raw evidence** (`text_quote`, `char_range`, `page`, `section`) is unchanged from M3.0-B. It is validated by the
existing `_check_locator` against the verified **raw** snapshot bytes. Used for `text/plain`, `text/markdown` and
`application/json` sources, and by humans.

**Extracted evidence** (`extract_quote`, new in migration 0008):
* **Fields:** the evidence row keeps `snapshot_id` and `snapshot_sha256` of the **raw** snapshot, so provenance and
  stale detection are unchanged. It adds:
  * `extraction_id` (FK `snapshot_extractions`, `RESTRICT`);
  * `extraction_sha256`;
  * the locator: the exact quote, 1–2,000 characters;
  * `excerpt_sha256 = sha256(quote as UTF-8)`.
* **Validation `_check_extract_locator`** (a new function beside `_check_locator`, which is not modified). It passes
  only if all of these hold:
  1. the raw snapshot verifies (`verified_bytes`);
  2. the extraction artifact verifies against its recorded `sha256` and `size_bytes`;
  3. `extraction.snapshot_sha256 == snapshot.sha256`, and re-running `extractor` on the verified raw bytes
     reproduces the extraction **byte for byte**, which proves the derivation;
  4. the quote occurs as an exact substring of the extraction text, with no whitespace or case normalisation. A
     near-miss is dropped, not "fuzzily" accepted.
* **CHECK constraints** on `claim_evidence` after 0008:
  * `locator_type IN ('text_quote', 'char_range', 'page', 'section', 'extract_quote')`;
  * `(locator_type = 'extract_quote') = (extraction_id IS NOT NULL AND extraction_sha256 IS NOT NULL)`.
* **Canonical package hash:** for `extract_quote` items only, the M3.0-B canonical evidence object gains two keys,
  `extractor` and `extraction_sha256`. Raw evidence objects are byte-identical to M3.0-B, so existing hashes are
  unaffected. The contract revision is noted in `M3_0_B_API_CONTRACT.md` when implemented.
* **Human route:** the human version-creation route (`POST /research-packages/{id}/versions`) accepts
  `extract_quote` with an `extraction_id`, so a human can keep agent-found extracted evidence in version n+1.
* **Stale and integrity rules extend M3.0-B:**
  * a package version citing an extraction is stale under the same rule as before (a newer raw snapshot);
  * if an extraction artifact fails verification or re-derivation, the citing version reports
    `extraction <id> failed integrity` in `stale_reasons`, and approval is refused.
* **Re-checks:** verification runs in `2-assemble` and again in the persist step. A mismatch fails the stage with
  `evidence_integrity`.
* **Tests:** the injection fixtures under §13 (T-INJ) must produce no state change beyond a normal draft, and no
  claim disposition above `unresolved`.

---

## 11. Failure handling and retry semantics

| Category (stage run `error_category`) | Source | Stage outcome | Ledger | User option |
|---|---|---|---|---|
| `disabled` | Flag off | Start returns `409` | none | — |
| `authorization_invalid` / `authorization_consumed` / `authorization_revoked` | Step 1, or the dispatch boundary (the authorization is not `consumed` by this job) | `failed` | none | New authorization |
| `project_confidential` | `POST …/authorizations` (`409`), the step 1 re-check, or **the dispatch boundary**, where a disable committed before the boundary (§5.4) | Refused, or `failed` before any gateway call | none | Enable cloud processing explicitly, start a new attempt |
| `input_too_large` / `too_many_messages` | The stage-start dry render (`422`, nothing queued), or step 2 | Refused, or `failed` | none | Choose fewer or smaller sources |
| `precheck_blocking` | Fact Checker step 3 with `generate_on_blocking = false` | `failed`; the deterministic report is kept | none | Resolve the blockers, start a new attempt |
| `model_unavailable` | `resolve_for_generation` refuses (not `available`, disabled, no key) | `failed` before any call | none | Run a model check, choose a model, start a new attempt |
| `input_invalid` / `unsupported_source_type` / `evidence_integrity` | Step 2 | `failed` | none | Fix the inputs, start a new attempt |
| `provider_error:<category>` (authentication, rate_limited, timeout, unavailable, invalid_request, content_filtered, …) | The generate step, `ProviderError` category | `failed`. For the Fact Checker, its deterministic report survives (§3.5). | one row, the outcome from the gateway | New attempt. **No automatic retry.** |
| `accounting_error` | `GatewayAccountingError` | `failed` | possibly unknown | Inspect the ledger; new attempt |
| `invalid_output` | Validate-step schema or deterministic failure | `failed`; issues kept in `output.json` | one row (succeeded) | New attempt |
| `gate_no_longer_met` | Persist-step re-check (for example, upstream became stale during generation) | `failed`; output kept as an artifact and not persisted | one row | Re-approve upstream, start a new attempt |
| `interrupted_needs_verification` | Lease lost, VERIFY policy | `needs_verification` | `started` or `unknown` | New attempt after reading the warning |
| `cancelled` | User | `cancelled` | `cancelled` if a call had started | New attempt |

**Invariant:** the number of ledger rows for a workflow run equals the number of stage runs that reached their
generate step (`3-generate`, or `4-generate` for the Fact Checker). A test enforces it.

---

## 12. Persistence and API changes (to be implemented later, migration `0008`)

### 12.1 New tables
All tables have an internal INTEGER key and a public UUID, `RESTRICT` foreign keys and immutability triggers where
noted. **No table stores derived state** (§1.1).

| Table | Key columns | Notes |
|---|---|---|
| `workflow_runs` | project, topic, format, the research package (created with the run), `version` (compare-and-set), `created_at`, `abandoned_at` | Facts only. There is **no `state` column**; the state is derived on read. |
| `workflow_stage_runs` | run, `stage` (`research`, `strategy`, `script`, `factcheck`), `attempt` (≥1, unique per run and stage), `job_id` (FK `jobs.id`, UNIQUE, NOT NULL), `authorization_id` (UNIQUE), the AgentSpec id, version and sha256, the model provider and id, the input refs (JSON of public IDs), `generate_on_blocking` (Fact Checker only), `idempotency_key` (UNIQUE) and request digest, `created_at`; the worker-written outcome fact `error_category` (nullable) | Status is **derived** from `jobs.status` (§1.1). A trigger allows UPDATE only of `error_category`, and only from NULL to non-NULL, once. Outputs are **not** a column (see `workflow_stage_outputs`). |
| `workflow_stage_outputs` | stage run (FK), `kind` (the `OutputKind` values, §3.1), `output_public_id`, `content_sha256`, `created_at`; UNIQUE `(stage_run_id, kind)` | Immutable registry of produced records. Each row is inserted in the same transaction as its record. Research, strategy and script have 1 row; the Fact Checker has 1 (deterministic only, after a failure) or 2. |
| `ai_run_authorizations` | project, run, stage, model, purpose, `privacy_class`, `acknowledgement_version`, `max_attempts` (CHECK = 1), `cost_status` (`unknown` or `price_snapshot`) and the price snapshot JSON, `status` (`granted`, `consumed`, `dispatched` or `revoked`), `expires_at`, `consumed_by_job_id`, `dispatched_at`, `revoked_at`, `revoked_reason` | Single-use. Expiry is evaluated against `expires_at` at consume time, never written by a reader. A trigger allows only `granted → consumed`, `granted → revoked`, `consumed → dispatched` and `consumed → revoked` (§5.4). `dispatched` and `revoked` are terminal. A CHECK requires `dispatched_at` to be set exactly when the status is `dispatched`. |
| `snapshot_extractions` | snapshot (FK), `snapshot_sha256`, `extractor`, `artifact_path`, `sha256`, `size_bytes`, `truncated`, `created_at`; UNIQUE `(snapshot_id, extractor)` | Immutable (§10.2) |
| `scripts` / `script_versions` | script: project, plan. version: script, `version`, `plan_version_id`, format, `content_sha256`, the artifact path and size, `word_count`, `estimated_seconds`, `origin`, `created_by_stage_run_id` (UNIQUE) | Versions are immutable |
| `script_claim_refs` | script version, scene ordinal, claim (FK) | Immutable |
| `fact_check_reports` | script version, `kind` (`deterministic` or `agent`), `script_sha256`, `content_sha256`, `created_by_stage_run_id`, `blocking_count`; UNIQUE `(created_by_stage_run_id, kind)` | Immutable (§3.5) |
| `fact_check_findings` | report, ordinal, `origin` (`deterministic` or `agent`), scene, sentence, assessment, claim refs, quote (nullable), snapshot (nullable FK), extraction (nullable FK), `blocking` | Immutable |

### 12.2 Column additions and rebuilds

| Table | Change | Method |
|---|---|---|
| `research_package_versions` | `origin` (`human` or `agent`, default `human`), `created_by_stage_run_id` (nullable FK; UNIQUE through a partial index where it is not NULL) | `ADD COLUMN` plus index |
| `content_plan_versions` | the same | `ADD COLUMN` plus index |
| `projects` | `confidential` (NOT NULL, default **1**), `cloud_opt_in_version`, `cloud_opt_in_at`, and the consistency CHECK (§5.3.1). Existing projects become confidential. | `ADD COLUMN` with constant defaults |
| `claim_evidence` | the `extract_quote` locator type, `extraction_id` (FK) and `extraction_sha256`, and the new CHECKs (§10.3) | **Table rebuild** (the CHECK changes) |
| `approvals` | `script_version_id` (the third target; exactly one of three), `fact_check_stage_run_id` (nullable FK), `deterministic_report_sha256` and `agent_report_sha256` (nullable; all three set exactly when `script_version_id` is set, CHECK), `acknowledged_findings` (JSON, nullable) | **Table rebuild** (the CHECK changes) |

* **Rebuild discipline** for `claim_evidence` and `approvals`, following the 0005/0006 patterns:
  * a read-only preflight refuses custom triggers, partial or expression indexes, dependent views, and unreadable
    metadata;
  * the batch rebuild runs under the migration environment's foreign-keys-off procedure, with a full
    `foreign_key_check`;
  * the application's own immutability triggers on both tables (`trg_claim_evidence_no_update` and `_no_delete`,
    `trg_approvals_no_update` and `_no_delete`) are dropped before the rebuild and **recreated** after it;
  * the post-rebuild verification compares every row with `EXCEPT` both ways, plus the index signatures and the
    trigger set, and rolls back on any difference;
  * the downgrade refuses while any `extract_quote` evidence, script approval or other M3.1 row exists.

### 12.3 Endpoints
All are under `/api/v1`, use public UUIDs and strict bodies. The authorization and stage-start routes return `409`
when the flag is off. **Every `GET` is read-only** (§1.1).

| Method and path | Purpose |
|---|---|
| `GET /ai/cloud-processing-acknowledgement` | `{version, text}`, the current cloud-processing acknowledgement |
| `POST /projects/{project_id}/cloud-processing/enable` | `{expected_version, acknowledgement_version}`, the opt-in (§5.3.1) |
| `POST /projects/{project_id}/cloud-processing/disable` | `{expected_version}`. In one transaction it re-enables confidential mode and revokes `granted` and `consumed` authorizations. Returns `{project, revoked_authorization_ids[], already_dispatched: [{authorization_id, stage_run_id, dispatched_at, provider_contact}]}`. Requests in `already_dispatched` are authorized for dispatch and cannot be recalled or revoked; `provider_contact` reports whether the provider was actually contacted so far (§5.4). |
| `POST /projects/{project_id}/workflow-runs` | Create a run: `{topic, format, idempotency_key?}`. Creates the run's research package. |
| `GET /projects/{project_id}/workflow-runs`, `GET /workflow-runs/{run_id}` | List and detail: the derived state, stage runs (derived status), stale reasons, and a ledger summary per currency (unknown stays null) |
| `POST /workflow-runs/{run_id}/authorizations` | `{stage, model: {provider_id, model_id}, privacy_class, acknowledgement_version}`. Fails closed on a confidential project. Returns the authorization and the exact disclosure text. |
| `POST /workflow-runs/{run_id}/stages/research` | `{authorization_id, agent_spec: {id, version, sha256}, snapshot_ids[1..20], idempotency_key?}` returns `202 {stage_run, job_id, status_url}`. Dry render first: `422 input_too_large`. |
| `POST /workflow-runs/{run_id}/stages/strategy` | `{authorization_id, agent_spec, package_version_id, brief, idempotency_key?}` |
| `POST /workflow-runs/{run_id}/stages/script` | `{authorization_id, agent_spec, plan_version_id, idempotency_key?}` |
| `POST /workflow-runs/{run_id}/stages/factcheck` | `{authorization_id, agent_spec, script_version_id, generate_on_blocking?: false, idempotency_key?}` |
| `GET /workflow-stage-runs/{stage_run_id}` | Derived status, error category, input and validated-output hashes, ledger attempt, the authorization status (including `dispatched_at`), the derived `provider_contact` (`not_contacted`, `possibly_contacted` or `contacted`, §5.4), and `outputs: [{kind, id, content_sha256}]` from `workflow_stage_outputs` in `OUTPUT_KIND_RANK` order (§3.1). For the Fact Checker it **also** returns `deterministic_report` and `agent_report`, each `{id, content_sha256}` or `null`. Never the prompt or the raw output. |
| `GET /snapshot-extractions/{id}` | Metadata and integrity status (verification and re-derivation), and the text as a JSON string, like snapshot content |
| `GET /scripts/{script_id}`, `GET /script-versions/{id}`, `GET /fact-check-reports/{id}` | Read |
| `POST /script-versions/{id}/approve` and `/reject` | `{expected_sha256, fact_check_stage_run_id, deterministic_report_sha256, agent_report_sha256, acknowledged_finding_ids[], note?}`. Both reports are resolved only through that stage run's outputs (§3.5). |
| `POST /workflow-runs/{run_id}/abandon` | `{expected_version}` |
| `GET /agent-specs` | Read-only list of `{id, version, sha256, purpose, output_schema}` for the UI to send back |

Cancellation reuses `POST /api/v1/jobs/{job_id}/cancel`, so no new route is needed. The M3.0-B version-creation
route gains `extract_quote` evidence with `extraction_id` (§10.3).

---

## 13. Implementation sequence and tests

Each batch is a separate branch and commit. Each one gets focused tests, then one `scripts/check.ps1` run, then an
independent audit. Model execution stays behind the flag throughout.

| Batch | Scope | Exit tests |
|---|---|---|
| **M3.1-A** | Migration 0008 (§12.1–12.2, including the `claim_evidence` and `approvals` rebuilds and the confidential columns), the domain services for runs, stage runs, authorizations, extractions, scripts and reports (no jobs yet), `derive_run_state`, `JobQueue.enqueue_in`, the cloud-processing enable and disable routes, and the read and create routes behind the flag. Stage starts return `409 disabled`. | Migration upgrade, downgrade and guard, with trigger recreation after the rebuilds; immutability triggers; the authorization single-use compare-and-set; T-CONF-*; T-RO-*; derived state and stale propagation; public-UUID-only responses |
| **M3.1-B** | AgentSpec registry and the exact hash framing (§6.1), the extractor `html-text/1` and extraction records (§10.2), `_check_extract_locator` (§10.3), and the deterministic renderer with chunking and refusals (§10.1) | T-HASH-*, T-HTML-*, T-LIM-*; golden prompt bytes; extractor fixtures |
| **M3.1-C** | The stage handler skeleton (§4) with the five steps (and the six-step variant hook), the dispatch boundary (§5.4), the `workflow_stage_outputs` registry, `RetryPolicy.VERIFY`, catalog registration only under the flag, and the Research stage end to end with a **mock adapter** | Listed below as T-RUN, T-CAN, T-RST, T-LED, T-INJ for the research stage |
| **M3.1-D** | Strategy, Script and the six-step Fact Check stages, and the G-S approval with both reports and acknowledgements | The full chain with mocks; the gates; T-FC-*; T-OUT-* |
| **M3.1-E** | Frontend (Codex): the authorization disclosure, stage start and status, the review screens and the stale reasons | Contract tests against the mocked API; no prompt or raw output in the UI |

**Test scenarios:**
* All tests use `httpx.MockTransport` adapters and the `no_real_network` fixture.
* No test uses real credentials or makes a provider call.
* Fake adapters return fixed JSON.

* **T-RUN-1** — The research stage creates exactly one package version with `origin = "agent"`, dispositions only
  `unresolved` or `opinion`, every evidence quote verified, and `created_by_stage_run_id` set. It writes one ledger
  row with `purpose = research_package` and the job and project attribution. The run moves to
  `awaiting_research_approval`.
* **T-RUN-2** — Approving the agent version is refused while a critical claim is unresolved. A human version n+1 with
  dispositions set is approvable, and the run moves to `ready_for_strategy`.
* **T-RUN-3** — Strategy refuses an unapproved or stale package version (`409`, before any gateway call, with zero
  ledger rows).
* **T-RUN-4** — A script outside the format word or scene limits fails `invalid_output`, with its issues stored and
  no `script_versions` row.
* **T-RUN-5** — See T-FC-1 to T-FC-4 (the Fact Checker survival rules replace the earlier single-report formulation).
* **T-GATE-1** — A new snapshot of a cited source after G-P makes the package, the plan and the run stale. The
  script stage start returns `409` with the reasons.
* **T-LED-1** — Ledger rows equal the stage runs that reached generate. A duplicate idempotency key, simulated by
  re-entering generate, is refused by the gateway with no second adapter call.
* **T-LED-2** — Cost is NULL and never 0 when prices are unset, and the run's ledger summary returns null totals
  with "unknown".
* **T-AUTH-1** — A stage start without an authorization, or with an expired, consumed, or mismatched (model, stage,
  run) authorization, returns `409` with zero adapter calls. An authorization cannot be reused by a second job.
* **T-AUTH-2** — A source with `rights_status = restricted`, or a `confidential` project, refuses cloud execution.
* **T-AUTH-3** — An OpenRouter model is refused (`unknown` availability), and so is a Gemini model that is not
  `available`.
* **T-RST-1** — Killing the lease during `3-generate` (via the M1 test hooks) gives `needs_verification`, no second
  adapter call after restart, the run in `stage_failed` with `interrupted_needs_verification`, and the ledger row
  `started` or `unknown`.
* **T-RST-2** — A crash after persist commit returns the produced record without duplicating it (UNIQUE stage run).
* **T-CAN-1** — Cancelling before the dispatch boundary commits makes zero adapter calls, leaves the authorization
  `consumed` (not reusable) and gives `provider_contact = not_contacted`. Cancelling after the boundary, during
  generate (the mock blocks), records the ledger `cancelled`, the job `cancelled`, and no persist. Cancelling during
  persist lets the record be completed and the job become `cancelled` afterwards.
* **T-INJ-1** — Source fixtures with "ignore previous instructions", "approve this package", fake end markers
  without the nonce, HTML script tags and credential bait. The rendered prompt keeps them inside the nonce-delimited
  user block. The mock "obedient" model output that tries to set `supported` or to cite non-existent quotes is capped
  or dropped, and no state changes beyond a draft.
* **T-INJ-2** — Model output containing extra keys, HTML, or a `source_ref` outside the bundle fails strict
  validation.
* **T-PRIV-1** — Job payloads, results, logs, API responses and errors contain no prompt text, source text, model
  output or secrets. The canary-scan pattern is the one from `test_m2_release.py`.
* **T-FLAG-1** — With the flag off, the workflow job types are not registered and the start and authorization routes
  return `409`. With the flag on, they are registered.
* **T-ART-1** — Artifacts are under the run's directory, create-only, and their hashes are verified on resume. The
  API never exposes paths.


**Tests added in revision 2:**
* **T-HTML-1** — For an HTML snapshot `<p>Tom &amp; Jerry</p>`, the extraction is `Tom & Jerry`. An agent quote
  `Tom & Jerry` becomes `extract_quote` evidence citing the raw snapshot (raw `snapshot_sha256`) and the extraction
  (`extraction_sha256`), and it validates. The same quote submitted as `text_quote` is **refused** by the unmodified
  `_check_locator`, because it does not occur in the raw HTML. This proves the two families are not conflated.
* **T-HTML-2** — Tampering with the extraction artifact, or changing the recorded `snapshot_sha256`, makes
  `_check_extract_locator` fail at assembly or persist (`evidence_integrity`). An already-persisted version reports
  `extraction … failed integrity` in `stale_reasons`, and approval is refused.
* **T-HTML-3** — A near-miss quote (extra space, different case, or a quote spanning text removed by extraction) is
  dropped and recorded as an issue, never accepted.
* **T-HTML-4** — `extract_quote` items add `extractor` and `extraction_sha256` to the canonical hash. A package
  version with only raw evidence has a hash byte-identical to the M3.0-B formula (a regression test against the
  M3.0-B vector).
* **T-LIM-1** — A 70,000-character ASCII source is split into exactly `30000 / 30000 / 10000` characters at the
  rule's boundaries. Every message is ≤ 32,000 characters, and concatenating the parts reproduces the source text
  exactly.
* **T-LIM-2** — A source with no newline and no whitespace is hard-cut at 30,000 characters. A source containing
  4-byte code points is never split inside a code point.
* **T-LIM-3** — A set whose rendered UTF-8 bytes exceed `max_input_bytes` (for example 40,000 four-byte characters
  in under 32,000-character messages) returns `422 input_too_large` **at stage start**. No authorization is
  consumed, no job is queued, and there are zero adapter calls.
* **T-LIM-4** — A set needing more than 64 messages returns `422 too_many_messages`. A task message over 32,000
  characters returns `422 input_too_large`, and it is never split.
* **T-LIM-5** — The dry render at stage start and the real render in step 2 produce the same byte count; only the
  nonce differs, and it has the same length.
* **T-CONF-1** — A newly created project, and every project existing before 0008, has `confidential = true`.
  Authorization returns `409 project is confidential`, with no row inserted.
* **T-CONF-2** — Enabling needs the current `acknowledgement_version` and `expected_version`; with a stale version
  of either, it returns `409`. On success it records the version and time, and `GET` shows them.
* **T-CONF-3** — Disabling revokes `granted` and `consumed` authorizations in the same transaction. A job queued before the disable
  fails in step 1 with `project_confidential` and makes zero adapter calls.
* **T-CONF-4** — `PATCH /projects/{id}` with `confidential` returns `422` (an unknown field). An inconsistent row,
  forced through the database in a test, fails closed at authorization.
* **T-FC-1** — With a mock provider error at `4-generate`: the deterministic report and its findings exist,
  `precheck.json` exists, one ledger row exists (provider error), and there is **no** agent report. The stage run is
  `failed` with `provider_error:*`, and G-S approval returns `409`.
* **T-FC-2** — With a worker kill during `4-generate`: the deterministic report survives, the job is
  `needs_verification`, there is no agent report and no second adapter call.
* **T-FC-3** — With a precheck blocker and `generate_on_blocking = false`: zero adapter calls, zero ledger rows, the
  deterministic report is persisted with `blocking_count > 0`, and the stage is `failed` with `precheck_blocking`.
  With `true`: generation runs, and G-S is still refused while `blocking_count > 0`.
* **T-FC-4** — On success there are exactly two reports (`deterministic` and `agent`) for the same stage run and
  script hash. Re-entering step 3 or step 6 does not duplicate them (UNIQUE on stage run and kind). G-S approval
  needs both report hashes.
* **T-RO-1** — Every workflow `GET` route runs with a write-detecting fixture: a SQLAlchemy `before_flush` hook and a
  connection-level `BEGIN IMMEDIATE` spy raise on any write. Reads of stale runs, expired authorizations and
  stage runs whose job died still succeed and report the derived state without writing.
* **T-RO-2** — After an upstream change makes a run stale, two consecutive `GET`s return the same derived state,
  and the database bytes are unchanged (same file hash with the WAL checkpointed).
* **T-RO-3** — Two concurrent stage starts for the same run: one returns `202`, the other `409`. Exactly one stage
  run and one job exist, and they are linked. No stage run without a job and no job without a stage run is ever
  visible, even when `enqueue_in` is forced to fail (the whole transaction rolls back).
* **T-HASH-1** — The fixture spec directory hashes to the committed expected value (the exact §6.1 framing).
* **T-HASH-2** — Changing one byte, swapping the file order, adding a fifth file, adding a BOM, or using a CRLF line
  ending each changes the hash or fails the registry load. A `.gitattributes` check asserts the `eol=lf` rule exists.


**Tests added in revision 3** (race tests control ordering with `threading.Event` barriers and real SQLite
`BEGIN IMMEDIATE` locking, never with sleeps; the adapter is a mock that counts calls):
* **T-DSP-1, disable wins.** A barrier holds the worker after `2-assemble`, with the authorization `consumed`. Then
  the disable route runs and commits, and the barrier is released. Result: the boundary sees `confidential = 1` (the
  authorization is already `revoked` by the disable), **0 adapter calls**, 0 ledger rows, job and stage `failed` with
  `project_confidential`, the authorization `revoked` with `revoked_reason = cloud_processing_disabled`, and the
  disable response lists it in `revoked_authorization_ids`.
* **T-DSP-2, boundary wins.** A barrier holds the worker immediately after the boundary commit and before
  `gateway.generate`. Then the disable route commits and the barrier is released. Result: the authorization stays
  `dispatched`, and the disable response lists it in `already_dispatched` with the right `stage_run_id` and
  `provider_contact = not_contacted` (no ledger row yet). After release, exactly **1 adapter call** and 1 ledger
  row are made. The mock succeeds, so `provider_contact = contacted`, and the output is persisted only by the
  normal persist rules.
* **T-DSP-3, concurrency.** The disable and the boundary are fired concurrently 50 times with randomised barrier
  release order. Every iteration ends in exactly one of the T-DSP-1 or T-DSP-2 outcomes. The adapter is never
  called when the authorization ended `revoked`, and an authorization is never both `revoked` and `dispatched`.
* **T-DSP-4, interruption after the boundary, before the ledger.** The worker is killed after the boundary commit
  and before `begin_attempt`. Result: the job is `needs_verification`, the authorization `dispatched`, 0 ledger rows,
  0 adapter calls, and after a restart still 0 adapter calls. A forced re-entry of phase A is refused because the
  authorization is already `dispatched`. The stage reads `provider_contact = not_contacted`, and the badge says
  "Dispatch authorized before cloud processing was disabled" with "The provider was not contacted."
* **T-DSP-5, interruption after the ledger insert.** The mock blocks in `generate` and the worker is killed. Result:
  `needs_verification`, the ledger `started` or `unknown`, exactly 1 adapter call in total, none after a restart, and
  `provider_contact = possibly_contacted` with "The provider may have received and processed this request, and
  billing may have occurred."
* **T-DSP-6, no transaction across I/O.** An instrumented engine asserts that no write transaction is open when the
  mock adapter's request starts, in every stage, including the Fact Checker's `4-generate`.
* **T-DSP-7, UI text.** The mocked UI contract test asserts:
  * the two disable messages: "cancelled before anything was sent" for revoked authorizations, and "authorized for
    dispatch and cannot be recalled or revoked" for `already_dispatched`;
  * the badge "Dispatch authorized before cloud processing was disabled";
  * the three `provider_contact` texts;
  * that **no** text says the request was "sent" or that results "will be saved" for a `dispatched` authorization.
* **T-OUT-1, successful output.** A successful Fact Checker run gives `StageResult.outputs` with exactly two entries
  (`fact_check_report.deterministic`, then `fact_check_report.agent`), whose IDs and `content_sha256` equal the
  reports. `GET /workflow-stage-runs/{id}` returns the same `outputs` plus `deterministic_report` and `agent_report`.
  Research, strategy and script runs each have exactly one output.
* **T-OUT-2, provider failure.** A mock provider error at `4-generate` leaves `workflow_stage_outputs` with only the
  deterministic row. `GET` returns `deterministic_report` set, `agent_report: null` and the stage `failed`. There is
  no job result (`jobs.result_json` is NULL), but the registry still shows the committed report.
* **T-OUT-3, idempotent recovery.** Re-entering `3-precheck` or `6-persist` for the same stage run (a simulated
  crash after commit) creates no second report and no second output row. Both UNIQUE keys hold, and the existing
  rows are returned.
* **T-OUT-5, output order.** For a successful Fact Checker run, `outputs[0].kind == "fact_check_report.deterministic"`
  and `outputs[1].kind == "fact_check_report.agent"`, in both `StageResult` and `GET /workflow-stage-runs/{id}`.
  The fixture inserts the agent output row with an **earlier** `created_at` than the deterministic one, and the
  test compares against `sorted(kinds)`, so both alphabetical and timestamp-only ordering would fail it.
* **T-OUT-4, G-S binding.** Approval with report hashes from two **different** fact-check stage runs, a missing
  agent row, a wrong hash, or a report whose `script_sha256` is not the current script hash returns `409`. The
  correct pair from one stage run succeeds and is stored with that stage run.

**Acceptance criteria for M3.1 as a whole:**
1. All of the T-scenarios pass with mocked adapters, including T-HTML, T-LIM, T-CONF, T-FC, T-RO, T-HASH, T-DSP
   and T-OUT (including T-OUT-5).
2. `scripts/check.ps1` passes.
3. No real provider call happens in CI.
4. `STUDIO_ENABLE_AI_WORKFLOWS` defaults to `false`.
5. Every model request goes through `ModelGateway`, with exactly one ledger row per generate step, and there are no
   automatic retries or fallbacks anywhere.
6. Agent output can never approve, verify or delete anything, or skip a gate.
7. The independent audit is passed.
8. Enabling real execution is a separate owner decision after B1/B5/B8/B9 (§2).

---

## 14. Explicitly out of scope for M3.1
* Fetching URLs or feeds.
* Local inference.
* Project AI profiles beyond the per-authorization model choice.
* Multi-call agents, tool use, and automatic repair calls.
* Parallel stages.
* ADK.
* Metadata Studio.
* Footage, timeline, narration, FFmpeg, publishing and analytics (M4–M6).
