# Risk Register, Assumptions & Recovery
## GTA VI Content Factory & AI Agent City

### 1. Current implementation risks

| Risk | Effect | Required mitigation / evidence |
|---|---|---|
| **SQLite write contention or database loss** | State, cost reservations, or job ownership may be inconsistent or unavailable. | Same-host SQLite WAL only; serialize mutations; perform and verify backups; reconcile reservations and jobs from durable state before resuming. Backup cadence, retention, and restore time are **TBD** until host capacity and operating needs are measured. |
| **Budget race between concurrent paid requests** | Concurrent requests can exceed job, daily, or monthly caps. | Reserve estimated cost in a serialized transaction before dispatch; include outstanding reservations in all cap checks; settle idempotently; freeze paid work when capped. Unknown estimate/price blocks execution. |
| **Windows subprocess or file lifecycle failure** | Renderer/encoder child processes may remain after cancellation; open handles may block cleanup or atomic replacement. | Track process IDs/handles; terminate process trees and wait for exit; test cancellation and restart on Windows; preserve last valid checkpoint and use same-volume atomic replacement where supported. Exact durability under power loss is **TBD**. |
| **Workspace escape or shared-media mutation** | A worker may overwrite unrelated data or unapproved shared assets. | Normalize and resolve paths on Windows, reject traversal/reparse-point escapes, constrain all writes to the job workspace, enforce read-only shared inputs, and verify boundaries in tests. OS-level isolation is deferred. |
| **Duplicate YouTube upload after timeout/retry** | An upload may succeed remotely while the client misses the response, causing duplicate publication. | Persist an idempotency/request record before transmission; record resumable upload/session identifiers where supported; reconcile uncertain outcomes with platform readback before retry. Exact API support and reconciliation behavior are **TBD** until verified. |
| **Invalid or incomplete recovery checkpoint** | A resumed job can skip or corrupt a production stage. | Versioned atomic manifests with required-artifact hashes; validate before resume; preserve last known-good artifacts; rerun only the invalid stage. |
| **External service terms, availability, or cost change** | Research, AI, TTS, or publishing integrations may become unavailable or non-compliant. | Keep one MVP connector/provider/path; verify official terms, endpoint access, OAuth, quotas, and price before live use; fail closed and keep manual/dry-run fallback. |
| **Delayed or missing audience analytics** | Feedback loop cannot tune research scoring during the production trial. | Keep analytics out of the Phase 4 production/cost gate; report availability and latency separately. Static deterministic scoring remains in use. |
| **Gameplay rights cannot be established** | Launch or post-launch footage cannot safely enter production. | Accept only user-owned or otherwise documented permitted assets with evidence and allowed-platform scope; reject unknown rights. Never infer permission from clip duration or editing. |

### 2. Assumptions and verification register

| ID | Assumption | Status / verification |
|---|---|---|
| **ASM-01** | Renderer performance and practical output settings on the named Windows host. | **TBD**; record host CPU/GPU/RAM, OS, settings, duration, memory, output integrity, and repeat runs in Phase 3. Do not set a speed guarantee before measurement. |
| **ASM-02** | Selected TTS service availability, terms, price, and output quality. | **TBD**; verify before choosing the single MVP path. |
| **ASM-03** | Local word alignment accuracy and runtime on host hardware. | **TBD**; measure against a known fixture. |
| **ASM-04** | SQLite write serialization and WAL behavior under actual local concurrency. | **TBD**; Phase 1 stress and restart evidence. |
| **ASM-05** | Provider/model endpoint, exact model ID, pricing and usage reporting. | **TBD**; official source and timestamp required before live call. |
| **ASM-06** | Telegram artifact size/delivery behavior and applicable terms. | **TBD**; verify with mock tests and current official limits before operational use. |
| **ASM-07** | Rockstar Newswire RSS endpoint, terms, and availability. | **TBD**; verify before enabling the sole MVP connector. |
| **ASM-08** | Sustainable video throughput and quality. | **TBD**; report observed Phase 4 results; no fixed rate is guaranteed. |
| **ASM-09** | $0.50 per-video planning target. | **TBD**; empirical result only. Hard limits remain $0.75/job, $1.50 rolling 24 hours, $50/calendar month including reservations. |
| **ASM-10** | Audience demographics and feedback latency. | **TBD**; post-publication analytics where available; not a Phase 4 production gate. |
| **ASM-11** | Renderer license applicability. | **TBD**; verify current terms and project eligibility before automated production use. |
| **ASM-12** | Backup schedule, restore procedure, and recovery point/time objectives. | **TBD**; define and rehearse before production data accumulates. |
| **ASM-13** | Windows path, atomic replace, process-tree cleanup, and power-loss durability. | **TBD**; verify on the implementation host; document any limits. |
| **ASM-14** | YouTube OAuth, project verification, quota and upload idempotency/readback behavior. | **TBD**; current official documentation and sandbox/manual verification required before live publishing. |

### 3. Recovery runbooks

#### 3.1. Database or backup recovery

1. Stop dispatcher intake and paid requests.
2. Stop and wait for tracked worker/subprocess trees; do not terminate unrelated Python processes.
3. Preserve the database, WAL/SHM files, manifests, and logs before repair.
4. Restore or recover into a separate file; verify schema, referential integrity, job/task states, reservations, and settled ledger totals.
5. Reconcile in-flight requests with provider status where possible; unknown charges remain reserved until reconciled.
6. Resume only after validated state and checkpoint manifests are consistent.

Backup location, cadence, encryption, retention, and restore-time objective are **TBD** and must be selected before production operation.

#### 3.2. Paid provider outage or unknown response

1. Stop new paid dispatch and preserve outstanding reservations.
2. For a request with unknown outcome, reconcile provider usage/status before retry; do not blindly repeat a non-idempotent request.
3. If unavailable, mark the task retryable or failed according to its contract; continue only with an already selected compliant local/manual fallback. Do not switch to an unverified provider.
4. Release reservation only when no charge occurred or settlement is recorded.

#### 3.3. Worker or renderer hang (Windows)

1. Stop dispatch for the affected worker and signal cancellation.
2. Terminate the tracked process tree, wait for handles to close, then record exit status and logs.
3. Validate the last checkpoint manifest and hashes; remove only incomplete temporary outputs.
4. Requeue from the last valid checkpoint within bounded retry policy; quarantine the workspace if validation fails.
5. Escalate repeated failures for human review; never delete the last validated checkpoint.

#### 3.4. Publishing timeout or uncertain result

1. Keep the job in a publishing/reconciliation state and retain the request key/session metadata.
2. Query platform status/readback using the verified supported mechanism.
3. Mark published only after confirmed remote outcome. Retry only after evidence that the earlier attempt did not publish or resumable/idempotent semantics make retry safe.
4. If status cannot be determined, hold for human reconciliation; do not issue a second upload blindly.
