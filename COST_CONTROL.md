# Cost Control, Reservations & Budget Governance
## GTA VI Content Factory & AI Agent City

### 1. Principles and cost categories

A paid request is dispatched only after the Budget Governor records a reservation. The reservation and concurrent outstanding reservations count against all applicable caps. After a response, actual cost is settled atomically and unused reserved amount is released. Failed requests are settled from reported usage when available; unknown usage remains reserved until reconciled.

The ledger tracks seven categories: C1 AI inference, C2 subscriptions/licenses, C3 voiceover, C4 rendering compute, C5 infrastructure, C6 storage/transfer, and C7 developer tools. All incurred costs count toward monthly project spend. The rolling daily cap applies to variable operating spend in C1 and C3–C6. Recurring subscriptions/licenses (C2) and developer tools (C7) count toward the monthly cap; they also count toward a job cap only when a documented allocation attributes them to that job. Shared costs are allocated using a documented usage basis or included in monthly spend without fabricated per-video attribution.

### 2. Caps and formulas

Planning limits retained from the baseline are: **$0.75 per job**, **$1.50 per rolling 24 hours**, and **$50.00 per calendar month**. The **$0.50 per video** amount is a measured target, not a hard cap. These are internal spending limits, not provider prices or quota statements.

Let `A_job`, `A_day`, and `A_month` be settled actual spend in the relevant window; `R_job`, `R_day`, and `R_month` be outstanding reservations; `E_job` be the configured per-job cap; `E_day = $1.50`; and `E_month = $50.00`. For request estimate `x`, define `x_job` as the portion attributed to this job, `x_day = x` for C1/C3–C6 and zero for C2/C7, and `x_month = x` for every category. Before dispatch, permit a reservation only if all applicable conditions are true:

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
For C2/C7 costs, omit the daily term; if no job attribution is supported, omit the per-job term. The reserve operation stores the category and applicability used so settlement follows the same accounting rules.

The monthly cap is calendar-month based; the daily cap is rolling 24 hours. Since all applicable limits apply concurrently, available spend is constrained by the tightest remaining balance. The $1.50 variable daily maximum alone permits at most $46.50 over 31 days; the $50 monthly cap remains necessary because monthly-only C2/C7 charges also count toward it. Reservation creation, cap checks, and settlement/release are serialized in one database transaction. An over-cap estimate is rejected before request dispatch. On cap breach, new paid work is frozen and active work follows its safe cancellation policy; a human cannot override the hard cap without an explicit audited configuration change.

### 3. Estimate and settlement

For metered requests, the estimate is calculated from maximum planned input/output units and the verified catalog price. Formula for token-priced requests:

```text
estimated_cost = (max_input_tokens * input_price_per_token)
               + (max_output_tokens * output_price_per_token)
```

Per-million prices are divided by 1,000,000. Other meters use the provider's documented unit and price. If usage bounds, price, or meter are unknown, a paid call is blocked. Settlement uses returned actual usage and the same verified price snapshot, records both estimate and actual, and releases the reservation difference. Any provider bill discrepancy is reconciled into the ledger; no unverified price or quota is assumed.

### 4. Ledger and circuit breakers

Each record includes request/idempotency key, job/task IDs when applicable, category, provider, catalog ID/model ID, units, estimated amount, settled amount, price source/date, reservation status, response status, latency, and timestamps. Reservation and settlement operations are idempotent.

Circuit breakers: per-job reservation ceiling; rolling-24-hour ceiling; calendar-month ceiling. Rejection freezes new paid requests and records a reason. A warning threshold is **TBD** and will be configured only after operating data supports one. Budget status is available to the administrator.

### 5. MVP cost scope

MVP begins with one configured AI provider and one selected TTS path; actual price and availability remain **TBD** until verified. Research uses one compliant connector; publishing is YouTube-first and stays dry-run/manual until current OAuth, quota, project verification, and privacy behavior are confirmed. Optional providers, premium voice services, other platforms, and paid analytics integrations are deferred.

The seven-day Phase 4 production/cost trial measures actual settled costs and outstanding reservations against the caps. It does not depend on delayed audience analytics. Report both total project spend and job-attributable spend, with shared-cost allocation disclosed.
