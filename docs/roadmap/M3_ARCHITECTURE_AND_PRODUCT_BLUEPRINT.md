# M3 Architecture and Product Blueprint

**Status:** Proposed architecture; planning document only
**Prepared:** 2026-11-21
**Repository:** eminsultanov7777/gta6-media-studio
**Remote baseline inspected:** feature/m2-ai-provider-gateway at b543e5ec0b5a174f4b345bb167f5e22572f245e5
**Batch 6 baseline:** bd9d717071463371620e33e68cdf6ea80e392b7a
**Working tree note:** While preparing this document, Claude's Batch 7 UI changes appeared locally and then arrived as remote commit b543e5e. The final baseline was rechecked at that commit. Batch 7's file summary and commit message were inspected read-only; this is not a Batch 7 audit.
**Scope:** Propose M3 architecture and product sequencing. This document does not claim M2 Batch 7/8 or any M3 feature is complete.

---

## 1. Executive recommendation

Build M3 as a **human-directed, sequential content workflow** on the existing local application, SQLite database, M1 JobRunner, and M2 ModelGateway. A runtime “agent” is a versioned software role and skill executed by a shared worker, not a dedicated model, process, API key, or autonomous service. Start with one useful vertical slice: approved research inputs → evidence-backed research package → human-approved content plan → script draft with claim references → fact-check report → human revision/approval.

Use ordinary Python for stage transitions, validation, rights checks, admission, cancellation, and approvals. Use the model only for bounded drafting, extraction, ranking, and suggestions. Every model attempt must call the existing gateway and be charged to the existing usage ledger. Store substantial prompts, source snapshots, scripts, and reports as private artifacts under DATA_ROOT; place only validated identifiers, bounded options, and artifact references in job payloads/results. Use existing jobs and hashed job-step checkpoints rather than adding another queue.

Do not add Google ADK to the first M3 milestone. ADK can be evaluated later as an optional workflow adapter if it demonstrably reduces implementation effort. It must call the existing ModelGateway through a custom model bridge or controlled model interface; ADK must never own provider keys, provider selection, privacy enforcement, retries, or usage accounting. Direct use of ADK provider model integrations would create a parallel provider path and is out of bounds.

Keep the publishing boundary simple: M3 prepares, compares, and reviews drafts. M4 adds footage/timeline/render/QC. A later publishing milestone may prepare a confirmed upload, but actual publication requires human approval tied to the exact render hash and explicit privacy choice. No M3 agent can publish.

### Current status versus proposal

| Area | Status at inspected baseline |
|---|---|
| M1 worker, SQLite job queue, leases, cancellation, retry and hashed step artifacts | Implemented and described in docs/ARCHITECTURE.md §4 |
| M2 contracts, Windows Credential Manager, provider/model registry, ModelGateway, per-attempt usage/cost ledger, Gemini/OpenRouter adapters, AI management API, model-less provider-test job | Implemented through Batch 6 at remote SHA above |
| M2 Batch 7 AI settings frontend | Implemented in remote commit b543e5ec0b5a174f4b345bb167f5e22572f245e5; not independently audited here |
| M2 Batch 8 hardening/release gate | Still pending; Batch 7 report says the probe-cancellation race was carried to Batch 8 |
| Project, source, claim, research package, content plan, script, asset, timeline, render, and review domain records | Proposed; not part of the checked-in M2 baseline |
| Runtime agent orchestration and content modules | Proposed M3 work; not implemented |
| ADK, local Ollama adapter, Groq/Hugging Face adapters, multimodal analysis, publishing automation, Agent City | Deferred / optional; not assumed available |

## 2. Product and architecture principles

1. **One local application.** Keep FastAPI, one SQLite database, one M1 worker system, and local storage. Do not add Redis, Celery, a second queue, microservices, Kubernetes, or a separate agent server.
2. **Explicit workflow, bounded model roles.** Python code defines ordering and guards. An agent cannot create arbitrary jobs, call tools outside its allowlist, choose an unapproved model, or approve its own output.
3. **One gateway for every model call.** Provider adapters remain behind ModelGateway; there is no direct provider SDK use from a page, job, agent, ADK, or tool.
4. **Evidence is data.** Research claims cite immutable source snapshots and precise locators. A language model can propose a claim status but cannot turn a claim into “verified” without valid evidence and deterministic policy checks.
5. **Least authority.** Each role receives only the inputs and local tools needed for its stage. No model receives filesystem access, unrestricted shell, browser session, credentials, or publish capability.
6. **No silent paid routing.** Free quota, price, privacy, and provider health are volatile and must be represented explicitly. Missing price is unknown, not zero. A provider outage or policy mismatch fails the task rather than triggering a paid fallback.
7. **Artifacts are versioned and attributable.** Prompts/skills, model references, source snapshots, outputs, job IDs, project IDs, and gateway request/ledger records are linked. Each revision creates a new version; old approved artifacts remain inspectable.
8. **Human gates are durable states.** A worker never waits while a user reviews. The stage job finishes into an awaiting-review domain state, releases the worker slot, and a later explicit user action enqueues the next stage.
9. **Human approval is mandatory.** Approval applies to a specific immutable package/plan/script/render version and hash, never to “whatever is current.” Approval to publish does not imply that the system is authorized to publish automatically.
10. **No assumed rights.** Recording ownership, public availability, or an AI-generated output does not itself establish commercial or derivative-work rights. Rights uncertainty blocks use in a final render or upload preparation.

## 3. Minimal agent team and role contracts

An “agent” is a code-owned AgentSpec: stable role ID, versioned skill, input/output schema, allowed tools, required model capabilities, risk tier, and policy. Initial implementation can use static Python registration plus versioned prompt/skill files; it does not need an agents table or one model per role. A model can serve several roles. Role-specific configuration can select a model reference from the registry while using the same SecretStore and gateway.

| Agent | Purpose, inputs and outputs | Tools / capabilities | Local model suitability | Human gate | Failure / retry |
|---|---|---|---|---|---|
| **Research Agent** (rc_trend_scout) | Turns user-approved topic prompts and supplied source records into a structured research package. Inputs: project, topic, approved URLs/files, source policy, language, freshness window. Outputs: source snapshots, summary, candidate claims, uncertainty labels, citations/locators, and gaps. | Read only the explicitly admitted source snapshot; optional future approved feed adapters. Text generation, long-context summarization, structured JSON. No open-ended web crawling. | Adequate for summarizing supplied material and extraction when quality is tested; weaker at subtle source reconciliation. Local use is preferred for private drafts when hardware permits. | User approves source set/package before it becomes eligible for a content plan. It must not label facts verified by itself. | Transient transport failure: only an explicit job retry on a new attempt, with a new ledger entry per actual call. Invalid schema/source locator: bounded repair once only if separately ledgered; otherwise fail with issues. No hidden provider retry. |
| **Scriptwriter Agent** (pc_script_director) | Produces a draft from an approved plan and eligible claims. Inputs: approved research package/plan, format (Short or Long-form), voice/style version, target length/pacing, rights-cleared asset references or approved no-media plan. Outputs: versioned script with sections/scenes, narration, on-screen text, claim IDs, source references, and visual intent. | Structured text generation; reads approved artifacts; deterministic word count/pacing checks. No direct asset file browsing or publishing. | Often sufficient for first drafts; quality can be tested with the project’s own rubric. A stronger model requires explicit cost/privacy choice. | Human approves the plan before drafting and reviews the script before production. Revision approval is explicit. | Invalid output fails schema validation; one controlled repair may run as a separately recorded gateway call. User revision creates a new script version; never overwrite an approved version. |
| **Fact Checker Agent** (rc_lore_verifier) | Audits atomic script claims against approved evidence. Inputs: script version, claim IDs, source snapshots/locators, evidence policy. Outputs: per-claim disposition (supported, contradicted, unresolved, speculation), cited excerpts/locators, rationale, blocking issues. | Read-only evidence access; deterministic quote/locator integrity checks; structured text reasoning. No source writes and no direct promotion to verified. | Useful as triage, not authority. A small local model can flag unsupported wording; important claims need human evidence review. | Human resolves critical contradictions and approves the report/script. Any unresolved critical claim blocks production admission. | Retrieval/locator errors are deterministic failures. Keep unresolved when evidence is insufficient. No autonomous retries that change claim status. |
| **Content Strategist Agent** (rc_topic_pitcher) | Converts an approved research package into candidate packaging and a production plan. Inputs: package, saved channel voice/audience goals, target format, user-supplied performance notes. Outputs: candidate angles, hook, title candidates, audience promise, outline/scene budget, risk notes. | Read selected project/channel notes; structured generation and ranking. No live channel analytics unless a later authorized integration exists. | Local model is sufficient for brainstorming and variants; human judgment dominates packaging. | Human approval required for ContentPlan and angle before script generation. | Stale package or claims fail closed. Re-run only after source/package change or explicit revision; do not silently change approved angle. |
| **Video Editor Assistant** (pc_visual_compositor) | Proposes an editable deterministic timeline from an approved script and analyzed footage. Inputs: script scenes, media metadata, sampled frame/scene analysis, rights state, project profile. Outputs: timeline JSON with source asset IDs, rational/frame-based in/out points, tracks, overlays, narration/caption references, warnings. It suggests edits; FFmpeg execution is deterministic backend work. | Read metadata and approved frame proxies only; future FFprobe and frame sampling; timeline schema validator. Visual/video understanding is required only if local frame-analysis quality meets benchmark. Start with human-labeled clips and scene intent. | Local models preferred for private footage, but visual quality depends on VRAM and model accuracy. Start with deterministic metadata and optional human notes; remote visual analysis is opt-in and rights/privacy checked. | Human reviews timeline/preview before render; any uncleared asset blocks render. | Missing media, mismatched frame rate, or invalid ranges are deterministic errors. Never substitute unapproved footage. Revision creates a new version; FFmpeg may retry only after validation. |
| **Metadata and SEO Agent** (da_metadata_assistant) | Drafts YouTube title, description, chapters, tags and thumbnail text from approved script/render metadata. Inputs: script and claims, actual duration/chapters, channel voice, selected audience/query notes. Outputs: versioned metadata candidates with assertions linked to evidence and no unsupported promises. | Deterministic duration/chapter calculation plus bounded text generation. No account credentials, upload API, scraping, or publication action. | Local model is adequate for variants and cleanup. External model use follows privacy and paid-use choices. | Human selects and edits all metadata; publishing approval is separate and later. | Reject unsupported statements/claim references. Regenerate only on targeted user request with a new output version. |
| **Quality Assurance Agent** (pc_quality_assurance) | Combines deterministic checks and optional model review of script, timeline, render, captions, metadata. Inputs: immutable artifact versions and measured QC facts. Outputs: machine-readable QC report with hard failures, warnings, measurements, suggested fixes. | Deterministic media/schema checks are authoritative; model may classify/describe anomalies but cannot override hard checks. Text capability initially; visual/audio later. | Local model sufficient for textual rubric review. Rendering/media checks should be deterministic and local. | Human handles warnings and approves final render; hard failures prevent review-ready state. | Re-run deterministic QC on each new render. Avoid unlimited retry loops; preserve each report. |

### Agent execution contract

Every execution receives a validated, versioned input package and returns a strict versioned result. Record role ID/version, skill version/hash, requested and selected model references, privacy decision, start/finish status, job ID/attempt, input artifact hashes, output artifact hash, and safe failure category. Provider request details and costs belong to the existing per-attempt usage ledger, not copied into agent rows. Prompt text and completions remain in private artifacts only where functionality requires durable content; secrets and raw error bodies never enter artifacts.

Agent tools are plain typed functions with allowlisted arguments. Prefer deterministic tools: load approved package, list project assets, create artifact, compute timing, run FFprobe, validate schema. Do not expose generic shell, arbitrary HTTP, unrestricted path access, free-form SQL, Credential Manager, or YouTube publish tools to the LLM.

## 4. Google ADK evaluation

### Fit

ADK is a possible **in-process role/workflow adapter** above M1 jobs and below product workflow services. A bounded ADK run could implement a research or script stage, while the application still owns the durable job, step checkpoints, project authorization, approval state, model policy, artifact persistence, and usage accounting. ADK offers deterministic workflow patterns, and its model layer can be extended/wrapped for external integrations. Its documentation indicates older template workflow agents are superseded by graph-based/dynamic workflows, so adopting it introduces a moving API surface that must be pinned and re-evaluated.

### Safe integration boundary

If a later experiment proves value:

1. Define a GatewayBackedAdkModel / BaseLlm bridge (or supported equivalent). Its model invocation calls existing ModelGateway; it does not instantiate Gemini/OpenAI/LiteLLM clients itself.
2. Construct it per job with UsageAttribution from job/project/stage. Each model call is an ordinary gateway attempt and ledger row.
3. Give ADK only a narrow gateway facade and stage-specific tools. Never pass SecretStr, SecretStore, API key, manager, or adapter into ADK state, callbacks, tools, events, traces, or session storage.
4. Resolve provider/model and privacy constraints before starting the run. ADK cannot change model/provider, enable fallback, alter OpenRouter privacy parameters, or make an unledgered call. Enforce structurally by supplying only the gateway-backed model implementation.
5. Disable or sanitize ADK event/session persistence for prompts and outputs, or explicitly persist approved artifacts with the app’s DATA_ROOT policy.
6. Let M1 own cancellation and shutdown. Model/tool awaits must propagate cancellation; blocking work uses existing owned-thread/process helpers. Outer job checkpoints completed artifacts.
7. Keep local models behind an OllamaAdapter implementing the application contracts; ADK must not create its own Ollama path.

### Is ADK needed for first M3?

**No.** A small deterministic Python stage runner is the shortest, easiest-to-test path for the first Research → Script workflow. M1 already provides durable execution and cancellation; M2 provides provider normalization, secrets, and accounting. ADK adds runtime/session/event semantics, model integration surface, dependency/version lifecycle, and prompt-state leakage review. Revisit only after one workflow works end-to-end and a prototype proves concrete benefit without bypassing the gateway. Do not add ADK to M2 or make it a prerequisite for M3.

Official references: [ADK workflow agents](https://github.com/google/adk-docs/blob/main/docs/agents/workflow-agents/index.md), [ADK model integrations](https://adk.dev/agents/models/), [ADK custom agents](https://github.com/google/adk-docs/blob/main/docs/agents/custom-agents.md). Documentation and API surface can change; pin a released version and rerun contract tests if evaluated.

## 5. Provider and local inference strategy

The app should treat providers as inference endpoints with distinct policies, not interchangeable “free model” backends. A consumer plan names task requirements and privacy/cost constraints. Provider catalogs are curated and dated; free tiers, models, prices, limits, endpoints, and terms change. Do not encode a promotional credit as permanent behavior.

| Option | Free/API/local facts checked 2026-11-21 | Privacy and routing implications | Suitable M3 tasks / quality | Cost and integration |
|---|---|---|---|---|
| **Gemini Developer API / AI Studio** | API has free access for selected models and paid usage with model-specific quotas/prices. Current official pricing says free-tier content may be used to improve Google products; paid tier says it is not. Free quota is limited and varies by model/project. Consumer Google AI subscriptions are not API credits. | Do not send confidential/unpublished scripts or footage to free-tier API by default. Treat paid-tier privacy terms separately and show the selected tier/policy. An API key test says nothing about model availability or privacy tier. | Strong cloud text drafting and long-context synthesis; useful for script/strategy, but first workflow needs text only. | Direct REST adapter exists. Rates and quotas change; ledger keeps null when price is not configured. [Pricing](https://ai.google.dev/gemini-api/docs/pricing), [rate limits](https://ai.google.dev/gemini-api/docs/rate-limits). |
| **OpenRouter** | API aggregates paid and free variants. Free models have strict, changing quotas; current docs describe 20 RPM/50 RPD for :free variants on free account, higher daily quota after a credit purchase. Model availability and upstream limits vary. | Routing can select different upstream providers. Existing adapter sends data_collection deny, zdr true, allow_fallbacks false, but privacy routing feature/plan availability and endpoint eligibility must be checked; fail if restrictions cannot be honored. Current pricing page lists data-policy-based routing as unavailable on Free, so strict controls must not be assumed on every plan. | Broad experiments and comparison after approved privacy tier. Avoid sensitive inputs until exact plan and endpoint restrictions are verified. | Moderate complexity: one credential/API, but usage, model identity, endpoint privacy, routing and prices require care. No automatic fallback; unknown/stale price is not zero. [Free-model limits](https://openrouter.ai/collections/free-models/), [pricing/features](https://openrouter.ai/pricing), [ZDR/data policy](https://openrouter.ai/blog/insights/zero-data-retention/). |
| **GroqCloud** | Hosted API offers free and paid developer tiers with account/model-specific limits; exact quotas are live and change. Not local inference. | Groq says inference data is not retained by default, but inputs/outputs may be temporarily retained for reliability or abuse investigation (up to 30 days) unless ZDR controls are enabled. No training does not equal zero retention. | Fast text inference can suit classification, extraction and variants. Quality depends on exact model; verify structured output against tasks. | OpenAI-compatible APIs reduce adapter effort, but separate adapter and explicit data-policy support needed. [Rate limits](https://console.groq.com/docs/rate-limits), [data handling](https://console.groq.com/docs/your-data), [billing](https://console.groq.com/docs/billing-faqs). |
| **Ollama local** | Runs open-weight models on the user’s machine, generally without per-token API fee; hardware, memory, disk, electricity and latency are the costs. Local mode is distinct from Ollama Cloud, which is hosted and credit/plan based. | Local inference keeps prompt/response content on machine according to Ollama’s local product description. Secure local models/logs; allow only loopback endpoints controlled by app. Arbitrary endpoint URLs create SSRF/exfiltration risk. Cloud terms differ and are not local privacy. | Best privacy-first path for draft classification, extraction, brainstorming and basic fact-check triage if benchmark meets quality. May be too weak/slow for synthesis or complex script. | Moderate/high integration because M2 adapters are Gemini/OpenRouter, not Ollama. Add after hardware benchmark, model catalog, response limits, service identity and mock tests. [API](https://docs.ollama.com/api/introduction), [GPU](https://docs.ollama.com/gpu), [privacy](https://www.ollama.com/privacy), [pricing](https://www.ollama.com/pricing). |
| **Hugging Face Inference Providers** | Aggregates hosted providers. Official pricing currently describes small experimentation credits for free users (subject to change) and pay-as-you-go after exhaustion; model/provider vary. Inference Endpoints are separately provisioned paid infrastructure. | HF says it does not store routed request bodies/responses for training and keeps certain debug logs, but points to each underlying provider policy. HF is a broker, not a universal privacy guarantee. | Useful for experiments with open models and task-specific models later. Quality and availability vary; not a reliable first default. | Higher integration/policy complexity because provider identity, billing, limits, policies differ. Require provider allowlisting and adapter tests. [Pricing](https://huggingface.co/docs/inference-providers/en/pricing), [security/provider policies](https://huggingface.co/docs/inference-providers/security). |

These are official published product statements, not an endorsement or guarantee. Free quotas and promotional credits can change without a software release. Consumer subscriptions do not imply API entitlement; count only documented API credits/quota. Do not scrape or infer account quota; mark quota unknown unless a supported account API or user-entered limit supplies evidence.

### Recommended provider order for M3

1. **Local Ollama as optional privacy-first path**, only after benchmark and hardened loopback adapter. It is not required to start project/research foundations.
2. **Gemini paid API for opt-in cloud drafting**, with clear preflight disclosure and explicit paid-use authorization. Never silently use free tier for unpublished work because current free-tier data use differs.
3. **OpenRouter as optional comparison path**, only when exact request enforces approved privacy controls and endpoint eligibility. Never automatic fallback.
4. Evaluate Groq and Hugging Face later if task benchmarks show clear benefit.

One provider key per configured provider is enough. Agents are roles, not credentials. A model can serve multiple roles; every call still has distinct purpose, job/project attribution and ledger entry.

## 6. Model routing and paid/privacy policy

Add a provider-neutral TaskProfile and deterministic resolver above ModelGateway; do not place hidden routing in provider adapters or prompts. Resolution is **filter then rank**:

1. **Hard eligibility:** provider enabled; model registered and availability exactly available; adapter present; capability matches; context/output limits fit; credential configured; privacy tier satisfied; model not stale/deprecated; request parameters supported; paid-use mode permits paid routing.
2. **Cost gate:** if call may be paid, require explicit user opt-in for workflow/project. With known configured price and user budget cap, reject candidates whose conservative upper bound exceeds remaining budget. Unknown price is neither free nor zero. In free-only mode require a current explicit zero-price catalog entry and show quota uncertainty; otherwise reject as unverified.
3. **Availability/quota:** use model/provider health and quota evidence with checked_at, source and expiry. A key test is not model availability. Unknown/expired quota is not assumed available/free. No silent probe; an outbound probe is a separate visible, ledgered job.
4. **Privacy:** define job classes local_only, no_training, zero_retention, user_approved_standard. Each candidate needs evidence for provider, endpoint/model, account tier/settings and review date. Filter candidates that do not satisfy class. Provider fallback cannot escape restrictions.
5. **Ranking:** only after hard filters, order by user preference, measured latency, context fit, explicit cost preference and task benchmark. Persist selected candidate and reason before execution.
6. **No candidate:** surface configuration/eligibility error and ask user to change constraints. Never relax privacy, price, quota, model identity or paid authorization automatically.

Selection is not consent to spend. Before paid workflow, show provider, model, privacy tier, cost status (estimate or explicitly unknown), and that retries are separate attempts. Require confirmation. M2 accounting is not a hard spending cap. Before repeated multi-agent workflows, implement deterministic admission/reservation or cap calls and require per-run confirmation. Each actual provider request has one ledger row; each retry is explicit and separately accounted.

Conceptual interface:

| TaskProfile field | Meaning |
|---|---|
| task_id, required_capabilities | Stable purpose and model abilities |
| max_context_tokens, expected_output_tokens | Hard model fit constraints |
| privacy_class | Local-only or explicitly accepted remote policy |
| paid_mode | Denied, explicitly allowed, or bounded by configured price |
| preferred_model_ids | User preference, not a fallback list |
| max_latency_ms | Optional selection constraint |
| max_cost_nano_units | Optional cap when complete price data exists |
| allow_unknown_cost | Defaults false; enabling must be explicit and disclosed |

Resolved selection should record provider/model IDs, privacy evidence, cost/quota status, resolution time and reason. The chosen ModelReference goes explicitly into ModelGateway. Router never writes credentials or arbitrary endpoint URLs into job payload.

## 7. Product modules and dependencies

| Module | MVP scope | Later scope / dependencies |
|---|---|---|
| **Research Studio** | Project/topic intake; manual URLs/files; allowlisted official feeds only; source snapshot/hash; evidence-linked claims; package and plan versions; freshness and human approval. | Governed feeds, update detection, claim reuse, licensed third-party sources. No unrestricted crawling/social scraping. |
| **Script Studio** | Short and Long-form profiles; outline/script versions; sections/scenes; claim references; word-count/pacing checks; draft/revision/approved states; Markdown/JSON export. | Collaboration, revision carry-forward, style analytics, branching variants. |
| **Footage Analysis** | M4: media ingest, ffprobe facts, thumbnails/proxy frames, user labels/ranges; provenance and rights review. | Local vision first; opt-in cloud vision only after privacy/rights UX, multimodal contracts, bounded sampling and cost tracking. |
| **Timeline Builder** | M4: strict editable timeline JSON; asset IDs, frame/timebase, ranges, tracks, transitions, captions/narration; preview/validation; non-destructive. | Manual override UI, EDL/FCPXML handoff; never silently rewrite edits. |
| **Thumbnail Assistant** | Later M4/M5: concepts and text overlays based on user-provided or cleared images; generated images clearly labeled. | Image generation only after billing/rights/policy decisions and human review. |
| **Metadata Studio** | Draft title, description, chapters, tags, thumbnail copy from approved script and measured duration; assertions traced; human edits. | Search-volume integrations only through authorized service and explicit data use. No scraping. |
| **Content Calendar** | Later user-managed statuses and target dates; no external publishing needed. | YouTube account integration, scheduling and analytics only after M5 authorization design. |
| **Quality Control** | M3 script/claim checks; M4 deterministic media checks: artifact/codec/resolution/fps/audio/duration/silence/clipping/black-frame heuristics/subtitle coverage/rights. | Model review and retention prediction remain advisory; human decides. |

### Video timeline contract (M4 direction)

Video Editor Assistant produces a versioned edit decision document, not an opaque “edit” instruction. Timeline identifies exact asset version/hash, source timebase/frame rate, in/out frame or rational timestamp, destination track, trim, crop/scale, transition, audio gain, subtitle artifact and overlay parameters. Deterministic validation rejects negative/out-of-range intervals, missing assets, stale hashes, unresolved rights, illegal overlaps and unsupported profiles. FFmpeg consumes only validated timeline data and approved local files, writes staged output, and atomically promotes verified render. User changes create a new revision. Timeline remains editable/exportable, with optional NLE handoff; app never deletes original media or outputs automatically.

## 8. Workflow and human gates

```mermaid
flowchart TD
  U[User creates project and topic] --> SRC[Admit approved sources and snapshot]
  SRC --> R[Research Agent: package, claims, evidence]
  R --> RV{Human accepts sources and research?}
  RV -->|Revise / reject| SRC
  RV -->|Approve| CS[Content Strategist: candidate angles and plan]
  CS --> PV{Human approves ContentPlan?}
  PV -->|Revise| CS
  PV -->|Approve| SW[Scriptwriter: versioned script]
  SW --> FC[Fact Checker: evidence-linked report]
  FC --> SV{Human approves script and fact-check?}
  SV -->|Revise| SW
  SV -->|Approve| FA[Footage analysis and rights review - M4]
  FA --> TB[Timeline Builder / FFmpeg render - M4]
  TB --> QC[Deterministic QC plus advisory QA Agent]
  QC --> HR{Human approves exact render hash?}
  HR -->|Revise| TB
  HR -->|Approve| META[Metadata Studio prepares upload package]
  META --> PUB[Manual YouTube publishing by human]
  PUB --> ANA[Optional analytics - M6]
```

Each arrow is a persisted transition and authorization check. Human gates are product states such as awaiting_research_approval, awaiting_plan_approval, awaiting_script_approval, later awaiting_render_approval. They are not agent prompts. Approval stores reviewer, time, exact artifact/version/hash, decision, notes and relevant privacy/paid-use choice. Changed source/package/script/asset invalidates dependent approvals; status does not silently remain approved.

Complete future order: **Research → Fact Checking → Script → Footage Analysis → Timeline → Narration/Subtitles → FFmpeg Render → Quality Control → Human Approval → Manual YouTube Publishing → Analytics.** M3 ships only research/script portion. Audio, captions, footage, timeline/render depend on M4. Publishing automation is excluded; a human manually publishes after approving the exact output. Analytics is later and cannot block production.

## 9. Persistence and infrastructure

### Keep using

- **SQLite + Alembic:** one local DB, WAL, foreign keys, busy timeout, short serialized writes. Never hold a transaction across model/feed/media work. Every migration preserves data and passes fresh/upgraded schema comparison.
- **M1 JobRunner:** one queue, current lease/heartbeat/cancel/recovery and heavy/light slots. Research/scripts are light; FFmpeg/media heavy. Human waits finish jobs and release slots; explicit user action enqueues next stage.
- **M1 checkpoints/artifacts:** use job steps for deterministic stage outputs; store large content in hashed files. Verify hashes on resume. Job payload contains IDs/options/artifact references, not prompts or secrets.
- **M2 ModelGateway/SecretStore/ledger:** all outbound calls through gateway, with purposes such as research_summary, claim_check, script_draft, metadata_draft, visual_analysis. Pass job_id/project_id, request UUID and idempotency key. Unknown usage/cost remains null. Ledger is provider-call accounting, not agent-run table.
- **Protected DATA_ROOT:** source snapshots, scripts, timeline JSON, reports, proxies, renders under validated root. Normalize/contain paths; never remove user originals automatically.

### Proposed entities (add only when a vertical slice needs them)

| Entity | Key fields / constraints | Purpose |
|---|---|---|
| **projects** | Opaque ID, title, format/profile defaults, status, timestamps, archived flag | Authoritative project identity. Replace free-form jobs.project_id with restrictive FK only after reconciling existing values. |
| **source_records** | ID, project, kind/URL, rights/terms classification, origin policy, canonical metadata, admitted timestamp | Admitted source identity. URL alone is not durable evidence. |
| **source_snapshots** | ID, source ID, captured time, artifact path/hash/size/MIME, extractor version, metadata hash, stale/expiry | Immutable evidence basis. Store bounded files under DATA_ROOT; DB stores metadata/hash. |
| **claims** | ID, project/package scope, normalized statement, status, criticality, reviewer/status timestamps | Atomic fact. Version status changes; model cannot independently set verified. |
| **claim_evidence** | Claim ID, snapshot ID, locator, excerpt/hash, relation, reviewer | Many-to-many evidence traceability. Restrictive FKs; new snapshots create new links. |
| **research_packages** | ID, project, version, topic, freshness, source-set hash, artifact hash, status, job ID | Immutable research state; approval references exact version/hash. |
| **content_plans** | ID, project, package/version, format, angle/hook, audience promise, outline hash, status/approval | Must point to fresh approved package; required before script stage. |
| **scripts / script_versions** | Script ID/version, plan/package IDs, format, sections/scenes artifact/hash, claim refs, pacing metrics, status/approval | Immutable drafts/revisions; approval references a specific version. |
| **workflow_runs** (optional later) | ID, project/deliverable, plan/version, state/current stage/timestamps | Product-level state and human waits. Must not duplicate M1 queue/lease. Defer until needed. |
| **agent_runs** (only if needed beyond job steps) | ID, workflow, job FK, agent ID/version, skill hash, attempt/status, artifact refs/hashes, selected model, safe error, timestamps | Execution provenance only. M1 jobs/job_steps own lifecycle; do not duplicate provider usage/cost. Start with job-step metadata if enough. |
| **media_assets** (M4) | ID, project, local path/hash/size, media facts, source/creator, rights basis/evidence, allowed platforms, commercial-use, expiry/restrictions, reviewer/status | Rights-aware input. Recording ownership does not clear Rockstar IP rights. |
| **asset_usage** (M4) | Asset ID, deliverable/timeline version, scene/track/use interval | Recheck every exact render/publication candidate. |
| **timelines / timeline_versions** (M4) | Version, script version, profile, strict timeline artifact/hash, timebase, assets/intervals, status | Editable deterministic timeline input to FFmpeg. |
| **renders** (M4) | ID, timeline version, artifact/hash/size, FFmpeg profile/version, measured facts, QC report, status | Reproducible render identity. Approval uses hash, not mutable filename. |
| **reviews** (M5) | ID, artifact/version/hash, reviewer, decision, privacy choice, notes, timestamp | Human approval/revision/rejection tied to immutable deliverable. Recheck before upload. |

### Schema sequencing and integrity

Do not create all tables at M3 kickoff. Add project/source/package/plan migration for first workflow; add script tables when scripts persist. Back up before migration with existing path. Use strict enums/checks, unique version constraints, restrictive FKs and indexes for project/status/time and job links. Use compare-and-set version fields where API/user/worker races are possible. Verify artifact hashes. Never store secrets, session tokens, or credentials.

Projects are the first likely schema gap because M2 currently has nullable project attribution without a project FK. Migration should identify distinct existing non-null jobs.project_id values and map them through a reviewed policy or stop safely; do not silently lose data or fabricate projects.

## 10. Milestone roadmap and acceptance criteria

Current remote is Batch 7. Complete and independently verify M2 Batch 8 before starting M3 agent jobs. This blueprint does not replace M2 release verification.

### M2 completion (Batches 7–8)

**Deliverables:** provider settings UI; write-only key entry; model/default state; test-job status; usage view with unknown values distinct; synchronized OpenAPI types; final hardening and one full verification pass.

**Dependencies:** Batch 6 APIs, job, gateway, SecretStore and migration.

**Acceptance:** secrets never persist in browser cache/log/API; failed probe can be restarted as an explicit new job; provider key test never marks models available; OpenRouter privacy params remain; checks cover backend/frontend/schema/migrations/security; model availability remains unknown until a model-specific source is approved.

**Risks:** frontend cache leakage, uncertain credential cleanup, confusing key test with model health, absent quota awareness, changing prices and privacy settings.

**Testing:** mocked adapter/API/job integration; no paid calls; Windows Credential Manager integration when available; schema/client sync; M1→head migration; OpenRouter privacy request contract. Run full suite once at release gate.

### M3.0 — Project, source and approval foundation (recommended start)

**Deliverables:** project CRUD/list/detail; stable project FK design; source admission for manual URLs/text/files; immutable source snapshot/hash; basic research package/content plan schemas; explicit package/plan approval and stale-state rules; UI to inspect evidence. No autonomous web crawler and no multi-agent runtime yet.

**Dependencies:** M2 release gate, project/source policy, secure DATA_ROOT, M1 artifact helpers. Decide reconciliation for existing jobs.project_id values.

**Acceptance:** user creates project, adds admitted source, inspects snapshot metadata/hash, creates draft package/plan, approves/rejects exact version and sees stale versions. Unresolved critical claims/unapproved package cannot proceed. Foundation works without provider call.

**Risks:** source terms/rights, untrusted HTML/prompt injection, path/URL SSRF, freshness, migration of current project strings, oversized DB content.

**Testing:** migration with null/non-null project attribution; constraints/FKs; malicious URL/path and size cases; snapshot immutability; stale approval invalidation; API security; no arbitrary URL fetch absent allowlist.

### M3.1 — One sequential AI workflow and Script Studio MVP

**Deliverables:** static versioned AgentSpec/skills; deterministic stage runner in M1 JobRunner; Research Agent on supplied sources; candidate plans; Scriptwriter; Fact Checker report; script viewer/editor; human gates. All calls use ModelGateway and ledger; model policy selectable; no direct provider tool from agents.

**Dependencies:** M3.0; M2 gateway/UI; documented privacy/paid-use settings; selected models cannot remain unknown. Resolve model availability through approved documented method; key test is insufficient.

**Acceptance:** one GTA VI topic through evidence package → approved plan → script draft → fact-check report → approved/rejected script. Every model request has one ledger row with project/job/purpose; unknown price stays NULL; paid execution requires explicit authorization; local-only makes no cloud request; no fallback/retry changes provider/model/privacy. Restart resumes verified checkpoints; approval releases worker.

**Risks:** hallucinations, stale context, source prompt injection, accumulated spend, schema drift, cancellation around request, unknown model health, differing account data controls.

**Testing:** mocked providers/local adapter; fault injection at each stage; restart; duplicate enqueue/idempotency; cancellation and ledger completion; prompt injection fixtures; evidence checks; no-network fixture; paid authorization cases; task quality fixtures.

### M3.2 — Research quality, revision and metadata

**Deliverables:** claim/evidence browser; package freshness; targeted script revisions; Metadata/SEO drafts; titles/descriptions/chapters/tags; export; workflow activity and cost/unknown usage view.

**Dependencies:** M3.1; observed workflow; approved source integration; deterministic fact checks.

**Acceptance:** revisions rerun earliest affected stage with new artifact versions; downstream approvals invalidate; metadata assertions cite approved script/research; chapters derive from render when available and are marked estimated before; unknown cost is not shown as zero.

**Risks:** unwanted revision carry-forward, unsupported SEO claims, duplicate spend from reruns, unapproved third-party collection.

**Testing:** lineage/invalidation; metadata fact checks; calls/ledger per stage; pagination; idempotent restarts; no silent regeneration.

### M4 — Footage, timeline, narration/subtitles, FFmpeg and QC

**Deliverables:** rights-aware assets; ffprobe facts and proxy frames; optional benchmarked local visual analysis; timeline JSON editor; voice/TTS and subtitles after rights/price gates; deterministic FFmpeg render; QC report; hashed previews/renders.

**Dependencies:** M3 projects/scripts/plans; rights policy; Windows Job Object lifecycle; FFmpeg/FFprobe validation; audio/model cost/privacy decisions.

**Acceptance:** approved scene IDs map to cleared assets or approved no-media fallback; editable/versioned timeline; asset hashes checked; render uses heavy M1 job and resumes safely; QC measures integrity/streams/dimensions/fps/duration/audio/subtitles; rights/QC failure blocks review.

**Risks:** codec variance, hardware, timecodes, rights ambiguity, voice rights, large media, FFmpeg injection, cloud multimodal charges.

**Testing:** malicious paths/filenames; media corpus; frame/timebase boundaries; cancellation kills process tree; restart/hash mismatch; real Windows Job Object smoke; rights expiry; deterministic timeline/QC.

### M5 — Human review and manual publishing package

**Deliverables:** review workspace with script, preview, QC, metadata, chapters, thumbnail candidate, cost/unknowns and rights; exact-render approval/revise/reject; manual YouTube export package. Upload API is separate accepted scope/ADR.

**Dependencies:** M4 render/QC and metadata; immutable artifact versions; review authorization.

**Acceptance:** approval bound to exact render hash and metadata version with privacy choice; changed render/asset invalidates approval; no upload bytes in manual workflow; rejected content never returns silently.

**Risks:** stale approvals, rights ambiguity, accidental publication, wrong preview.

**Testing:** hash mismatch invalidates approval; rights expiry blocks; review audit trail; UI verification; export comparison; no upload/OAuth path unless separately approved.

### M6 — Optional analytics

**Deliverables:** authorized import of user-owned channel metrics, comparisons and evidence-backed manual suggestions.

**Dependencies:** M5; authorized API access/privacy; opt-in.

**Acceptance:** optional, never blocks new video, never autonomously changes model, plan, title or publication.

**Risks:** API quota/policy, interpretation, channel data sensitivity, feedback loops.

**Testing:** provenance, opt-out, token storage, quota handling, privacy/deletion.

## 11. Key risks and mitigations

| Risk | Mitigation / release gate |
|---|---|
| Models hallucinate lore/sources | Atomic claims, immutable snapshots, locators, advisory checker, unresolved-critical block and human evidence approval. Fluency is not verification. |
| Prompt injection in pages/comments/media metadata | Treat source as untrusted, delimit it, no tool authority in source context, allowlist fetchers, strip active markup, bound size/time and test malicious instructions. |
| Provider/privacy mismatch | Per-task privacy class and eligibility evidence; OpenRouter deny + ZDR; understand account tier. Fail closed if unsupported. Local-only never routes remotely. |
| Unexpected charges/retries | Explicit paid-use confirmation; each attempt ledgered; no hidden retries/fallback; unknown price shown unknown; pin model; later budget reservation before fan-out. |
| Connectivity test mistaken for usable model | Availability independent. Only model-specific validation may move unknown to available; key test is insufficient. |
| Broken resume/duplicate calls | Idempotency keys, step artifacts/hashes, one stage per job, persisted state, fault-injection tests; retries explicit and ledgered. |
| Approval refers to changed content | Bind approval to immutable version/hash; upstream changes stale descendants; before publication recheck rights/approval. |
| Media rights misrepresented | Evidence/expiry/platform/commercial-use fields; uncertainty blocks render/upload prep; human review. |
| SQLite schema/attribution drift | Introduce projects deliberately; reconcile existing project strings; restrictive FKs; backup/migration tests; one DB. |
| ADK duplicates provider control or leaks session data | Defer; if adopted, gateway bridge only, no ADK credentials, review persistence/redaction, integration tests. |
| Large context/file growth | Artifact files with hashes; bounded DB metadata; user-managed retention; no auto-delete; storage diagnostics before broad ingest. |

## 12. First-video path and M3 starting milestone

The shortest realistic path to a finished GTA VI video is not building all seven roles at once. Complete M2 release work, implement narrow project/research/script workflow, then M4’s minimum asset/timeline/render/QC path, then human review/export. First video can use user-recorded/rights-reviewed gameplay, a manually supplied source pack, local or explicitly approved model calls, one narration/subtitle path, one editable timeline, and human-run YouTube upload.

Recommended first M3 milestone: **M3.0 Project + Research Package + Human Approval Foundation**, followed by **one sequential Research→Plan→Script→Fact Check workflow**. Keep metadata suggestions only if they do not delay reliable scripts. Do not begin M4 multimodal agents until the workflow produces a grounded reviewable script and M2 model availability/privacy/cost gates are resolved.

Target end-to-end acceptance for first production video:

1. User creates a project and supplies a small permitted source set and own gameplay footage.
2. Research package captures source hashes and evidence-linked claims; unresolved critical facts are visible.
3. Human approves package and content plan.
4. Scriptwriter creates scene-structured script; Fact Checker produces evidence report; human approves exact script version.
5. Footage analysis produces reviewable clip selections and rights state; assistant constructs versioned timeline; user can edit it.
6. Local FFmpeg renders; deterministic QC passes and hashes output.
7. Review shows exact script, preview/render hash, QC, rights, metadata candidate, and known/unknown cost.
8. Human approves exact render and privacy choice, exports video/metadata, and manually publishes to YouTube.

## 13. Concrete implementation guidance

- Read docs/ARCHITECTURE.md, docs/DECISIONS.md and current M2 reports before coding. This document supplements them; it does not supersede ADRs or application invariants.
- Keep source changes in narrow batches with report and focused tests first; one full check run at agreed gate. Do not mix foundations, ADK, adapters and rendering.
- Put role prompts/skills in version-controlled files with stable IDs/version/hash. Changes affect reproducibility and may invalidate output approvals.
- Use strict versioned schemas. Reject unknown fields. Job payloads contain IDs, bounded options and artifact references, never source body, script body, keys, OAuth secret or raw error.
- Use M1 job steps for stage artifacts; mark complete only after atomic promotion/hash. Never delete user media or approved output.
- Keep one output per ModelGateway attempt. Use purpose constants and job/project attribution. Never estimate usage/cost by default.
- Separate suggestions from authorization. Only explicit human approval authorizes downstream work.
- Do not allow arbitrary user endpoints. Local Ollama should be loopback-only with destination controls and no credential forwarding.
- Preserve local token, Host, Origin and JSON API protections. No browser-held provider key.
- For each stage define no-network tests, mocked adapter tests, resume/cancel tests, privacy/paid-policy tests, migration tests and representative GTA VI acceptance fixture. Automated tests never use paid APIs.

## 14. Official references and change notes

Provider availability, rates, free quotas, account tiers and privacy terms are time-sensitive. Pages checked 2026-11-21; verify before implementing or advertising a tier as free/private.

- Google: [Gemini API pricing and data use](https://ai.google.dev/gemini-api/docs/pricing), [rate limits](https://ai.google.dev/gemini-api/docs/rate-limits).
- OpenRouter: [free models and limits](https://openrouter.ai/collections/free-models/), [plans/pricing](https://openrouter.ai/pricing), [ZDR/data collection](https://openrouter.ai/blog/insights/zero-data-retention/), [provider routing](https://openrouter.ai/blog/insights/ai-data-residency/).
- Groq: [rate limits](https://console.groq.com/docs/rate-limits), [data handling](https://console.groq.com/docs/your-data), [billing](https://console.groq.com/docs/billing-faqs).
- Ollama: [API](https://docs.ollama.com/api/introduction), [GPU support](https://docs.ollama.com/gpu), [privacy](https://www.ollama.com/privacy), [pricing](https://www.ollama.com/pricing).
- Hugging Face: [Inference Providers pricing](https://huggingface.co/docs/inference-providers/en/pricing), [security/provider policies](https://huggingface.co/docs/inference-providers/security).
- Google ADK: [workflow agents](https://github.com/google/adk-docs/blob/main/docs/agents/workflow-agents/index.md), [model integrations](https://adk.dev/agents/models/), [custom agents](https://github.com/google/adk-docs/blob/main/docs/agents/custom-agents.md).

This blueprint is an architecture proposal, not legal advice or a provider privacy guarantee. UI must distinguish provider claims, app-enforced controls, account settings and user assumptions.
