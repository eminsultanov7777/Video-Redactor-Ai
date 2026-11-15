# Cost Control, Reservations & Budget Governance
## GTA VI Content Factory & AI Agent City

### 1. Principles and cost categories

A paid request is dispatched only after the Budget Governor records a reservation. The reservation and concurrent outstanding reservations count against all applicable caps. After a response, actual cost is settled atomically and unused reserved amount is released. Failed requests are settled from reported usage when available; unknown usage remains reserved until reconciled.

The ledger tracks C1 research, C2 script/model generation, C3 TTS, C4 STT/alignment, C5 rendering, C6 production infrastructure, C7 storage/transfer, C8 publishing/API operations, C9 production subscriptions/licenses, and C10 developer tools/subscriptions. C1–C8 are runtime production spend and count toward production caps; C9 and C10 are excluded from those caps but included in a separate all-in report. Each record includes `content_format`, `production_stage`, `research_package_id`, and `deliverable_id` where applicable. Shared production costs are charged once; any allocation across outputs is separately labeled as an allocation, not additional actual spend.

### 2. Caps and formulas

Enforced runtime production limits are: **$1.50 per rolling 24 hours** and **$50.00 per calendar month**, shared across formats. Shorts have a **proposed $0.75 per-job cap** and **$0.50 per completed Short empirical target** (not a guarantee). Long-form per-job cap is **TBD until Windows benchmarking**, but must be a finite configured value before any paid call or production job is admitted. If no approved finite cap is configured, Long-form paid work is blocked. No provider price is assumed.

Let `A_job`, `A_day`, and `A_month` be settled actual spend in the relevant window; `R_job`, `R_day`, and `R_month` be outstanding reservations; `E_job(format)` be the finite configured format cap; `E_day = $1.50`; and `E_month = $50.00`. For request estimate `x`, define `x_job` as the portion attributed to this job, `x_day = x` and `x_month = x` for runtime categories C1–C8, and zero for C9–C10. Before dispatch, permit a reservation only if all applicable conditions are true:

```text
A_job   + R_job   + x_job   <= E_job
A_day   + R_day   + x_day   <= E_day
A_month + R_month + x_month <= E_month
```

The available reservation ceiling is the minimum remaining balance across the request’s applicable limits. For an operating-cost request attributed to a job:

```text
max_reservable = max(0, min(
  E_job   - A_job   - R_job,
  E_day   - A_day   - R_day,
  E_month - A_month - R_month
))
```
C9/C10 costs are outside production-cap reservation checks and remain visible in the all-in report. Shared ResearchPackage cost is reserved/settled once against the package and shared daily/monthly caps; it is not duplicated as actual spend on each deliverable. A documented allocation may be reported per deliverable while preserving the package-level total. Failed, rejected, cancelled and abandoned jobs remain in actual production cost reports; credits/refunds are recorded as separate adjustments, not deleted history. The reserve operation stores category, format, stage, package/deliverable IDs, and cap applicability so settlement follows the same rules. Research reservations (C1) are package-level and need no job. Every production reservation (C2–C8) runs the eligibility guard (ARCHITECTURE §2.4) in the same transaction and is refused unless the job's pinned ContentPlan and ResearchPackage are `APPROVED` and the package is fresh; this is the enforcement point that prevents any paid production without an approved plan.

All amounts are stored and compared as signed integer micro-dollars (1 USD = 1,000,000 micro-dollars); decimal formatting is presentation only. The monthly cap is calendar-month based; the daily cap is rolling 24 hours, with UTC timestamps. Since all applicable limits apply concurrently, available spend is constrained by the tightest remaining balance. The $1.50 variable daily maximum alone permits at most $46.50 over 31 days; the separate $50 monthly production cap still applies to runtime production spend across the calendar month. Reservation creation, cap checks, and settlement/release are serialized in one database transaction. An over-cap estimate is rejected before request dispatch. On cap breach, new paid work is frozen and active work follows its safe cancellation policy; a human cannot override the hard cap without an explicit audited configuration change.

### 3. Estimate and settlement

For metered requests, the estimate is calculated from maximum planned input/output units and the verified catalog price. Formula for token-priced requests:

```text
estimated_cost = (max_input_tokens * input_price_per_token)
               + (max_output_tokens * output_price_per_token)
```

Per-million prices are divided by 1,000,000. Other meters use the provider's documented unit and price. If usage bounds, price, or meter are unknown, a paid call is blocked. Settlement uses returned actual usage and the same verified price snapshot, records both estimate and actual, and releases the reservation difference. Any provider bill discrepancy is reconciled into the ledger; no unverified price or quota is assumed.

### 4. Ledger and circuit breakers

Each record includes request/idempotency key, job/task IDs when applicable, category, `content_format`, `production_stage`, `research_package_id`, `deliverable_id`, provider/catalog/model, units, estimated amount, settled amount, price source/date, reservation status, outcome (including failed/rejected/abandoned), latency, and timestamps. Reservation and settlement operations are idempotent.

Circuit breakers: per-job reservation ceiling; rolling-24-hour ceiling; calendar-month ceiling. Rejection freezes new paid requests and records a reason. A warning threshold is **TBD** and will be configured only after operating data supports one. Budget status is available to the administrator.

### 5. MVP cost scope

MVP begins with one configured AI provider and one selected TTS and STT path; actual prices and availability remain **TBD** until verified. Report costs by format and stage: ResearchPackage acquisition, script generation, TTS, STT, rendering, storage, publishing; report developer subscriptions separately. Research uses compliant sources; publishing is YouTube-first and stays dry-run/manual until current OAuth, quota, project status, and privacy behavior are confirmed. Optional providers, premium voice services, other platforms, and paid analytics integrations are deferred.

The Phase 4 trial measures actual settled runtime production costs and outstanding reservations against all caps, including failed, rejected and abandoned work. Report an all-in view with runtime, production subscriptions/licenses and developer subscriptions/tools separated. Unknown/unverified prices are not zero; block a paid task when its maximum reservation cannot be estimated within the remaining budget. Analytics is not a gate dependency. Report actual package spend once, plus disclosed non-additive allocation by deliverable.


All monetary persistence uses integer micro-dollars and UTC timestamps; never compare IEEE floating-point values. Store a verified price snapshot and maximum planned usage before reserving. When the service does not expose actual usage after an ambiguous outcome, keep the conservative reservation open and block further spending that could exceed any applicable cap until reconciled. Developer tool subscriptions are visible in the all-in report and excluded from production caps.
