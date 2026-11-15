# Risk Register, Assumptions & Recovery
## GTA VI Content Factory & AI Agent City

### 1. Current implementation risks

| Risk | Effect | Required mitigation / evidence |
|---|---|---|
| **SQLite write contention or database loss** | State, cost reservations, or job ownership may be inconsistent or unavailable. | Same-host SQLite WAL only; serialize mutations; perform and verify backups; reconcile reservations and jobs from durable state before resuming. Use a verified daily backup, configurable 7 daily / 4 weekly / 6 monthly rotation, monthly restore drill and off-device copy; confirm storage destination and recovery objectives before production. |
| **Budget race between concurrent paid requests** | Concurrent requests can exceed job, daily, or monthly caps. | Reserve estimated cost in a serialized transaction before dispatch; include outstanding reservations in all cap checks; settle idempotently; freeze paid work when capped. Unknown estimate/price blocks execution. |
| **Windows subprocess or file lifecycle failure** | Renderer/encoder child processes may remain after cancellation; open handles may block cleanup or atomic replacement. | Track process IDs/handles; terminate process trees and wait for exit; test cancellation and restart on Windows; preserve last valid checkpoint and use same-volume atomic replacement where supported. Exact durability under power loss is **TBD**. |
| **OneDrive placeholders or Long-form disk exhaustion** | Skills may not be hydrated locally; multi-segment Long-form media can exceed available disk or timeout limits. | Host task verifies a local hydrated skills checkout, `DATA_ROOT` outside OneDrive/repository/network shares, NTFS and free space. Long-form uses finite per-job disk reservations and measured configurable segment/render timeouts; stop safely before capacity is exhausted. |
| **Workspace escape or shared-media mutation** | A worker may overwrite unrelated data or unapproved shared assets. | Normalize and resolve paths on Windows, reject traversal/reparse-point escapes, constrain all writes to the job workspace, enforce read-only shared inputs, and verify boundaries in tests. OS-level isolation is deferred. |
| **Duplicate YouTube upload after timeout/retry** | An upload may succeed remotely while the client misses the response, causing duplicate publication. | Persist an idempotency/request record before transmission; record resumable upload/session identifiers where supported; reconcile uncertain outcomes with platform readback before retry. Exact API support and reconciliation behavior are **TBD** until verified. |
| **Invalid or incomplete recovery checkpoint** | A resumed job can skip or corrupt a production stage. | Versioned atomic manifests with required-artifact hashes; validate before resume; preserve last known-good artifacts; rerun only the invalid stage. |
| **External service terms, availability, or cost change** | Research, AI, TTS, or publishing integrations may become unavailable or non-compliant. | Keep one MVP connector/provider/path; verify official terms, endpoint access, OAuth, quotas, and price before live use; fail closed and keep manual/dry-run fallback. |
| **Delayed or missing audience analytics** | Feedback loop cannot tune research scoring during the production trial. | Keep analytics out of the Phase 4 production/cost gate; report availability and latency separately. Static deterministic scoring remains in use. |
| **Commercial GTA VI footage rights remain unresolved (critical)** | Rockstar policy describes its fan gameplay allowance as occasional and non-commercial; owning the recording does not clear underlying game IP, and this monetized production use may fall outside that policy. | Keep Rockstar gameplay/cinematics at `RIGHTS_REVIEW_REQUIRED`; block render-to-publish unless a documented permission or other reviewed rights basis covers the specific commercial use and platform. Status **OPEN**: while unresolved it blocks rendering of Rockstar or commercially uncleared assets, commercial GTA VI production and Phase 4 live publishing of GTA VI material. Phase 0 technical approval does not resolve it or grant any permission. |

### 2. Assumptions and verification register

| ID | Assumption | Status / verification |
|---|---|---|
| **ASM-01** | Renderer performance and practical output settings on the named Windows host. | **TBD**; record host CPU/GPU/RAM, OS, settings, duration, memory, output integrity, and repeat runs in Phase 3. Do not set a speed guarantee before measurement. |
| **ASM-02** | Single selected TTS service, terms, commercial rights, price, Windows availability, and output quality. | **TBD**; verify before choosing the single MVP path. |
| **ASM-03** | Local word alignment accuracy and runtime on host hardware. | **TBD**; measure against a known fixture. |
| **ASM-04** | SQLite write serialization and WAL behavior under actual local concurrency. | **TBD**; Phase 1 stress and restart evidence. |
| **ASM-05** | Provider/model endpoint, exact model ID, pricing and usage reporting. | **TBD**; official source and timestamp required before live call. |
| **ASM-06** | Telegram artifact size/delivery behavior and applicable terms. | **TBD**; verify with mock tests and current official limits before operational use. |
| **ASM-07** | Rockstar Newswire public API/RSS availability. | **TBD**; no documented public endpoint was verified in this review; use manual URLs and do not depend on undocumented JSON/GraphQL. |
| **ASM-08** | Sustainable video throughput and quality. | **TBD**; report observed Phase 4 results; no fixed rate is guaranteed. |
| **ASM-09** | $0.50 completed-Short target and format-specific unit costs. | Shorts target is empirical; proposed Shorts cap is $0.75/job. Long-form cap remains value TBD but finite and required before paid execution. Shared limits are $1.50 rolling 24 hours and $50/calendar month including reservations. |
| **ASM-10** | Audience demographics and feedback latency. | **TBD**; post-publication analytics where available; not a Phase 4 production gate. |
| **ASM-11** | FFmpeg build and linked component license applicability. | **TBD**; record binary provenance/configuration and review enabled components before production. |
| **ASM-12** | Off-device backup destination, encryption key custody and recovery point/time objectives. | Daily backup, 7 daily/4 weekly/6 monthly rotation and monthly restore drill are specified; select and verify protected off-device destination and RPO/RTO before production. |
| **ASM-13** | Windows path, atomic replace, process-tree cleanup, and power-loss durability. | **TBD**; verify on the implementation host; document any limits. |
| **ASM-14** | YouTube OAuth, project verification, quota and upload idempotency/readback behavior. | **TBD**; current official documentation and sandbox/manual verification required before live publishing. |
| **ASM-15** | Editorial duration, aspect/resolution/FPS, QC thresholds and Long-form cap/timeout/disk values. | **TBD**; configurable in versioned profiles, selected through human review and measured Windows host fixtures. |
| **ASM-16** | Research source snapshot retention rights and per-source freshness TTL. | **TBD**; preserve source URL/hash/locator regardless; store snapshots only where terms permit and set TTL per source. |

### 3. Recovery runbooks

#### 3.1. Database or backup recovery

1. Stop dispatcher intake and paid requests.
2. Stop and wait for tracked worker/subprocess trees; do not terminate unrelated Python processes.
3. Preserve the database, WAL/SHM files, manifests, and logs before repair.
4. Restore or recover into a separate file; verify schema, referential integrity, job/task states, reservations, and settled ledger totals.
5. Reconcile in-flight requests with provider status where possible; unknown charges remain reserved until reconciled.
6. Resume only after validated state and checkpoint manifests are consistent.

An approved off-device destination, encryption-at-rest method/key custody, and recovery point/time objectives must be selected before production. Retention is 7 daily, 4 weekly and 6 monthly; backup/restore is verified monthly.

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


### 4. External fact verification register (checked 2026-11-15)

| Statement | Status | Official source | Implementation consequence |
|---|---|---|---|
| YouTube `videos.insert` and `search.list` have separate call buckets (default currently 100 calls/day each); other methods share 10,000 units/day; upload calls cost 1 point in current docs. | **VERIFIED** | https://developers.google.com/youtube/data/determine_quota_cost | Record quota snapshot/date; recheck before live upload. Old 1,600-unit and six-upload/day assumptions are **OUTDATED**. |
| Poe provides an official external OpenAI-compatible API; limitations include unsupported structured outputs in its compatibility layer; Points are used for access. | **VERIFIED** | https://creator.poe.com/docs/external-applications/openai-compatible-api ; https://creator.poe.com/api-reference/createResponse | Candidate only; verify selected bot/model behavior and current points price before any production selection. |
| Active OHF-Voice Piper engine is GPL-3.0-or-later; voice model license is separate and requires model-card/lineage review. | **VERIFIED** | https://github.com/OHF-Voice/piper1-gpl | No commercial-use assumption; legal review plus specific voice documentation required before selection. |
| `edge-tts` wrapper is LGPL-3.0, with `src/edge_tts/srt_composer.py` separately MIT-licensed; it uses the Edge Read Aloud consumer endpoint, not the documented Azure Speech API; commercial grant/reliability are not established here. | **VERIFIED / TBD** (endpoint type verified; commercial rights TBD) | https://github.com/rany2/edge-tts ; https://github.com/rany2/edge-tts/blob/master/LICENSE | Exclude from default MVP; do not claim Microsoft universally forbids commercial use. |
| FFmpeg base is LGPL-2.1-or-later; optional GPL parts can make a build GPL. | **VERIFIED** | https://ffmpeg.org/legal.html | Record exact binary build/configuration and perform applicable compliance review. |
| Twitch uses token-bucket rate limiting and endpoint-specific costs. | **VERIFIED** | https://dev.twitch.tv/docs/api/guide/ | Connector deferred; verify endpoint scopes/limits at later implementation. |
| Reddit API access requires its provided OAuth access info; commercial use may require separate agreement. | **VERIFIED** | https://redditinc.com/policies/data-api-terms ; https://redditinc.com/policies/developer-terms | No Reddit RSS/JSON in MVP; defer until approval/access and terms are settled. |
| Rockstar policy supports limited fan gameplay uploads described as occasional and non-commercial, and reserves takedown rights; it does not grant blanket commercial reuse permission. | **VERIFIED** | https://support.rockstargames.com/articles/7bNaeoMFTV0iUDGhStTXvz/policy-on-posting-copyrighted-rockstar-games-material | User-owned recording does not clear game IP. Commercial rights uncertain means `RIGHTS_REVIEW_REQUIRED`; block automated publishing. |
| For standard channels, square/vertical videos uploaded since October 15, 2024 and up to three minutes can be categorized as Shorts. | **VERIFIED** | https://support.google.com/youtube/answer/15424877 | Keep technical eligibility separate from configurable editorial duration targets; do not encode a 58-second hard platform ceiling. |
| On November 2, 2026, YouTube Data API removed the unverified-project private-only restriction; omitting `privacyStatus` may default an upload to public. | **VERIFIED** | https://developers.google.com/youtube/data/revision_history | Always set explicit privacy; use unlisted test uploads and require human approval/privacy before production publication. |
| On November 3, 2026, `thumbnails.set` added custom thumbnail support for Shorts after processing completes. | **VERIFIED** | https://developers.google.com/youtube/data/revision_history ; https://developers.google.com/youtube/data/reference/rest/v3/thumbnails/set | Generate and review thumbnail before human approval; attach after processing and read back result before publishing completion. |
| YouTube monetization rules assess reused and repetitive/inauthentic content separately from copyright permission. | **VERIFIED** | https://support.google.com/youtube/answer/1311392 | Require distinct editorial value, cross-output differentiation and human review; no automated guarantee of monetization. |
| Rockstar public Newswire RSS or developer API is documented. | **TBD** (not verified; absence is not asserted as a fact) | https://www.rockstargames.com/newswire | Manual URL intake only; no undocumented internal endpoint. |
| Official YouTube caption download requires edit permission on the video; insufficient authorization returns forbidden. | **VERIFIED** | https://developers.google.com/youtube/v3/docs/captions/download | No third-party caption scraping/download as a default source; transcribe only permitted media. |
| GTA VI official release date is November 19, 2026. | **VERIFIED** | https://www.rockstargames.com/VI | Used only for pre-launch/launch/post-launch timing, not delivery commitment. |
| Official YouTube channel Atom feeds are an acceptable compliant first connector for the selected channel. | **TBD** for exact endpoint behavior/terms | https://www.youtube.com/feeds/videos.xml?channel_id= | Validate the specific channel feed and ingestion behavior before Phase 2 gate; fallback to manual source intake if unavailable. |

“Verified” records the source checked and implementation consequence, not a legal opinion. Recheck changing provider prices, quota values, service terms, model availability, and repository licensing when implementation begins. Unknown costs are never treated as zero.
