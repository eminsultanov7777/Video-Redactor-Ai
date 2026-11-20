# AI Strategy, Model Catalog & Skills
## GTA VI Content Factory & AI Agent City

### 1. MVP policy

The MVP uses deterministic code for parsing, deduplication, FTS5 lookup, research/evidence joins, ContentPlan validation, pacing, captions, asset selection and QC checks where possible. It uses one configured AI provider/model only for tasks that require generation. Provider/model selection is deployment configuration. Additional providers, tiers, local generation models, and automatic failover are deferred.

Paid AI calls require a cost reservation before dispatch and settlement after the response. A missing API key, unverified model, unknown current price, invalid catalog, or budget rejection must fail closed without a request. Tests use mocks and make no paid API calls.

### 2. Model catalog contract

`config/model_catalog.yaml` is the only source for model identity and pricing. The catalog contains one active primary entry for MVP:

```yaml
schema_version: "1.0.0"
models:
  - catalog_id: "script_primary"
    provider: "TBD"
    model_id: "TBD"
    availability_status: "UNVERIFIED"
    tested_at: null
    pricing_snapshot:
      input_per_million: null
      output_per_million: null
      currency: "USD"
      verified_at: null
      source: null
```

`TBD` values are planning placeholders and cannot be used to make a live call. Phase 3 records provider documentation/source, verification date, exact model ID, applicable pricing, and successful contract check before changing the entry to active. No availability, pricing, or free access is presumed. The application rejects unknown pricing and stale verification according to a policy threshold that remains **TBD** until verified.

### 3. Minimal router behavior

The router loads the configured primary entry, validates request/response contracts, applies timeouts and bounded retries for transient failures, and reports usage to the budget ledger. Automatic cross-provider fallback, multi-tier classification, local model fallback, and provider circuit-breaker cascades are deferred. Budget circuit breakers are mandatory and implemented in the Budget Governor, not duplicated in the router.

### 4. Versioned skills and validation

Prompts are versioned files under `skills/v{N}/`, stored in a hydrated local working tree (not cloud placeholders). `script_short.yaml` and the dedicated `script_longform.yaml` accept an approved ResearchPackage revision and human-approved ContentPlan deliverable. The Long-form skill returns outline, cold open, chapters/segments, narrative development, recap/conclusion, claim IDs, chapter timestamps, scenes and voiceover text. Deterministic validation checks profile-specific schema/pacing, source and claim traceability, duplication against sibling deliverables, glossary, banned content and rights eligibility before downstream work. Short and Long-form duration targets are configurable; their exact editorial values remain TBD.

Script text is the authoritative subtitle text. STT is used only to align timing and verify pronunciation; its transcript cannot replace known script words. Caption Builder applies profile styles/safe zones and emits ASS.

Word-count and duration bounds are configurable editorial targets, not claims of guaranteed spoken duration or retention. The exact initial targets require human review and remain **TBD** until approved. No LLM output can upgrade an unverified claim to verified status.

### 5. Development and production boundary

Codex, Claude Code, Gemini and Antigravity (if available) may be used simultaneously for independent development work. These are development-time tools; subscriptions do not grant production API access and are reported only in the all-in spend report. Production uses one configured provider and model through this router.

### 6. Cost and evaluation

All model requests use a pre-call estimated reservation and post-response settlement. The estimate uses verified catalog prices and the provider's documented usage fields; when either is unavailable, live execution is blocked. Per-request actual usage and price-source metadata are stored in the ledger.

Offline evaluation uses fixed fixtures and mock providers for both formats, package reuse, sibling deliverable differentiation, chapter segmentation, and revision invalidation. Promotion of a skill version requires schema checks, claim traceability, deterministic content guardrails, and an approved human quality rubric. Numerical quality, duration and cost thresholds are **TBD** until measured on selected provider/model and host.


### 7. Explicit MVP boundaries

One selected model, one provider adapter, no required fallback. Provider swaps use the common router contract. Hook generation and edge-case classification use deterministic methods unless they materially require the same configured model; there is no second tier. Poe has an official external OpenAI-compatible API but documented compatibility limits and point-based billing; it remains a candidate only, with price/terms/model verification required.
