# M3.1-C implementation notes

Branch `feature/m3-1-c-research-stage`, based on `integration/m3-1-ac` at `0078e64`. Specification:
`docs/roadmap/M3_1_IMPLEMENTATION_SPEC.md` (§3.1, §3.2, §4, §5.4, §6, §8, §10, §11, §13, batch M3.1-C).

`STUDIO_ENABLE_AI_WORKFLOWS` still defaults to `false`. Every test uses a mock adapter behind the real gateway and
ledger; no test calls a provider or uses a real credential.

## What is implemented

* **Stage runner** (`backend/app/workflows/stages.py`):
  * `StagePayload`, `StageOutputRef` and `StageResult` (§3.1);
  * the five named steps `1-authorize`, `2-assemble`, `3-generate`, `4-validate` and `5-persist` (§4);
  * the six-step layout (`3-precheck`) as a hook only. No stage uses it until the Fact Checker (M3.1-D).
* **Step 1:** one `BEGIN IMMEDIATE` transaction. It checks that the payload, job and stage run agree, the flag is
  on, the AgentSpec is current, the model is enabled and `available`, and the inputs are still fresh. It then
  consumes the authorization. On a confidential project it revokes the authorization and fails with
  `project_confidential`.
* **Dispatch boundary** (`dispatch_boundary`, §5.4): one short `BEGIN IMMEDIATE` transaction run through
  `ctx.run_blocking`. It reads the job's cancel request, the flag and the opt-in, then moves the authorization
  `consumed → dispatched`. Only after it commits is `ModelGateway.generate` called, once, with idempotency key
  `wf:<stage run>:generate`. There is no retry, no fallback and no repair call.
* **Artifacts:** `input.json`, `response.json` and `output.json` are written create-only under
  `projects/<project>/workflows/<run>/stages/<stage run>/`, as M1 artifact steps, so their hashes are verified on
  resume.
* **Output registry:** the domain record and its `workflow_stage_outputs` row are written in one persist
  transaction. A repeated persist returns the existing rows.
* **Failure categories** (§11) are recorded on the stage run before the job fails. Job errors and logs carry the
  category only.
* **Research stage** (`backend/app/workflows/research_stage.py`):
  * **Sources:** 1–20 snapshots that belong to the run's project, are the latest capture of an active,
    non-restricted source, and pass raw integrity. Text, Markdown and JSON are sent raw. HTML is sent as its
    `html-text/1` extraction, recorded through `ExtractionService` and verified. Any other type returns
    `unsupported_source_type`.
  * **Output:** strict `research.v1` parsing (`agents/research/v1/schema.py`).
  * **Evidence:** a quote from a raw text source becomes a `text_quote` checked by the unmodified `_check_locator`. A
    quote from an HTML source becomes an `extract_quote` checked by `verify_extract_quote`. Failing evidence is
    dropped and recorded in `output.json`.
  * **Dispositions** are capped at `unresolved` or `opinion`.
  * **Persistence:** through `PackageService.create_version_in` with `origin = "agent"` and
    `created_by_stage_run_id`.
* **AgentSpec `research/v1`** (`backend/app/workflows/agents/research/v1/`), loaded by `default_registry()`.
* **Stage start** (`WorkflowService.start_stage`):
  * the `agent_spec` must be the stage's current spec with its exact hash, otherwise `409`;
  * for Research, a read-only dry render with the placeholder nonce returns `422 input_too_large` or
    `too_many_messages`. This happens before any authorization is touched or any job is queued.
* **`GET /api/v1/agent-specs`** returns `{id, version, sha256, purpose, output_schema}` and never the prompts.
* **`GET /api/v1/workflow-stage-runs/{id}`** also returns `input_sha256` and `validated_output_sha256`, taken from
  the job's step records.
* **Catalog:** `ai.workflow.research` is registered only while the flag is on. It is light, `RetryPolicy.VERIFY`,
  `max_attempts = 1`, and not user-startable.

## Deviations and decisions

1. **Job step paths are hidden for workflow jobs.** The generic M1 route `GET /api/v1/jobs/{id}` returned every
   step's `output_path`. For `ai.workflow.*` jobs it now returns `null`, because spec §7 says the API never exposes
   artifact paths. Other job types are unchanged.
2. **`PackageService.create_version` was split.** It now calls `create_version_in(session, …)`, so the agent
   version and its output row commit in the same transaction. Validation, verification and the canonical hash are
   unchanged.
3. **The boundary reads `jobs.cancel_requested` inside its own transaction.** A cancel that commits before the
   boundary therefore always prevents the dispatch (T-CAN-1), even while the boundary thread is non-interruptible.
4. **Some free text in the model output fails the stage.** A credential-like value, a control character or markup
   in the summary, statements, rationales or gaps fails it with `invalid_output` rather than being stored.
5. **An unexpected handler exception is not passed through.** The job fails with a fixed message ("internal error"),
   so no exception text that could quote data reaches the job error.
6. **T-DSP-7 (UI texts) is not implemented here.** It is a frontend contract test and belongs to M3.1-E. The backend
   provides the data it needs: `provider_contact`, `already_dispatched` and `dispatched_at`.
7. **The generated `frontend/src/api/schema.d.ts` was regenerated** for the contract additions. No frontend code
   changed.

## Preserved for M3.1-D (not addressed here)

* **Audit conditions C1–C3 on `persist_fact_check_report` and `report_view`, for findings that cite only a raw
  snapshot:**
  * C1: no project check;
  * C2: no credential check on the quote, note or sentence;
  * C3: no check of the quote against the raw snapshot.

  They must be fixed before the Fact Checker is wired up. This batch does not touch them.
* **Design note:** the precheck must be able to record a failed extraction re-derivation as a blocking finding
  without persisting an invalid `extract_quote`. Today `persist_fact_check_report` refuses a finding that cites a
  failed extraction.
