# M3.0-B — Source Admission and Immutable Snapshots: Specification

**Status:** implemented on `feature/m3-0-b-source-admission`, branched from `feature/m3-foundation` at
`a48b2270`. It has not been audited yet. See `M3_0_B_IMPLEMENTATION_REPORT.md` for what was built and verified.

## 1. Specification sources

| Source | Where | Used for |
|---|---|---|
| M3 architecture and product blueprint | `docs/roadmap/M3_ARCHITECTURE_AND_PRODUCT_BLUEPRINT.md` (tracked) | Principles: evidence is data, immutable snapshots, artifacts versioned and attributable. Conceptual `source_records` and `source_snapshots`. Never store secrets. |
| Codex M3 implementation blueprint | `GTA6-m3-blueprint/docs/research/M3_IMPLEMENTATION_BLUEPRINT.md` (an untracked file in another local worktree, not in this repository) | §5 source management (source categories, provenance, snapshot fields, untrusted content), §8 sources API sketch, §13 "M3.0 Batch 2" scope and frontend expectations |
| Owner's M3.0-B task (bounded MVP) | the task brief for this batch | Manual admission only, atomic admission with the first snapshot, backend SHA-256, immutability, idempotency, no outbound fetching |

The original M3.0-A "M3 implementation plan" mentioned in the M3.0-A report is the Codex blueprint above. It
is a proposal, not an accepted specification. Where it conflicts with the owner's bounded MVP, the MVP wins;
each conflict is listed in §9.

## 2. Requirements (supported by the sources above)

* **R1.** Every source belongs to exactly one existing project. Project and snapshot evidence are never deleted
  (restrictive foreign keys, no delete operation).
* **R2.** A source records its provenance: title, optional URL, category (`official`, `licensed`,
  `user_provided`, `secondary`, `unknown`), and publisher, author and publication date when known (otherwise
  NULL, never invented). It also records its admission time.
* **R3.** A source has one or more immutable snapshots. Each records the capture time, capture method, content
  type, byte size and backend-computed SHA-256, and holds the captured content.
* **R4.** Captured content is untrusted data. It is never rendered as HTML and never interpreted.
* **R5.** No secrets or credentials are stored in source metadata or snapshots.
* **R6.** Public identifiers are UUIDs. Internal database keys are never exposed (M3.0-A boundary).
* **R7.** Archiving blocks new work but deletes nothing (M3.0-A project lifecycle, applied to sources).

## 3. Bounded MVP decisions (design assumptions)

These choices are made for this batch. They are not taken from an accepted specification.

* **A1. Manual admission only.** The caller submits the captured content together with its metadata. The backend
  makes no outbound request, does no fetching, crawling or scraping, and uses no browser automation. A URL is
  provenance only.
* **A2. Content is UTF-8 text in a JSON request.** The allowed `content_type` values are `text/plain`,
  `text/markdown`, `text/html` and `application/json`. `text/html` is stored as data and never rendered.
  Binary files and file uploads are deferred.
* **A3. Content is stored in SQLite as a BLOB.** It holds the exact UTF-8 bytes, at most 1,000,000 bytes per
  snapshot.
  * The blueprint proposes files under `DATA_ROOT`. Storing in the database instead gives three things for this
    bounded text MVP: admission is one atomic transaction (no orphan file can appear), database triggers can
    enforce immutability, and snapshots are included in the existing verified backups.
  * File storage remains the plan for large or binary captures.
* **A4. No admission states.** The blueprint's candidate, admitted and rejected states exist to gate fetching.
  With manual capture, the request itself is the admission, so a source is created already admitted, with its
  first snapshot. Review states are deferred.
* **A5. Provenance fields are immutable.** No edit endpoint exists. A correction means admitting a new source or
  capturing a new snapshot. Only the lifecycle fields (`status`, `archived_at`, `version`, `updated_at`)
  change, through archive and unarchive.
* **A6. Content that looks like a credential is refused.** If the metadata or content matches the existing
  `SecretRedactor` patterns (API keys, tokens, private keys, `password=...` and similar), the request is
  refused with `422` and the value is never echoed. This conservative policy can refuse a legitimate article
  that quotes such text.

## 4. Data model

**`sources`**

| Column | Notes |
|---|---|
| `id` | INTEGER primary key. Internal and never exposed. |
| `public_id` | Canonical lowercase UUID v4; UNIQUE, NOT NULL, format CHECK. |
| `project_id` | Foreign key to `projects.id`, `ON DELETE RESTRICT`. The internal project key. |
| `title` | 1–300 characters, required. |
| `url` | NULL, or an absolute `http`/`https` URL of at most 2,048 characters with no user info. |
| `source_category` | CHECK: one of the five categories in R2. |
| `publisher`, `author` | NULL or 1–300 characters. |
| `published_on` | NULL or `YYYY-MM-DD`. |
| `status` | `active` or `archived`. `archived_at` is set exactly when the status is `archived`. |
| `version` | ≥ 1, for compare-and-set. |
| `created_at`, `updated_at`, `archived_at` | UTC timestamps, fixed-width text. |
| `admission_idempotency_key`, `admission_request_sha256` | Both NULL or both set; the key is UNIQUE. |

Index: `(project_id, created_at)`.

**`source_snapshots`**

| Column | Notes |
|---|---|
| `id` | INTEGER primary key. Internal. |
| `public_id` | UUID v4, UNIQUE. |
| `source_id` | Foreign key to `sources.id`, `ON DELETE RESTRICT`. |
| `version` | ≥ 1; UNIQUE with `source_id`. Assigned 1, 2, 3, ... per source. |
| `captured_at` | Server time of the capture. |
| `capture_method` | CHECK `manual`. |
| `content_type` | CHECK: one of the four types in A2. |
| `content` | BLOB. |
| `size_bytes` | Equals `length(content)`, at most 1,000,000 (CHECK). |
| `sha256` | 64 lowercase hex characters (CHECK). |
| `retrieved_at` | Optional, supplied by the user: when they obtained the content. |
| `capture_note` | Optional, at most 1,000 characters. |
| `idempotency_key`, `request_sha256` | Both NULL or both set; the key is UNIQUE. |

**Database-level guards** (migration `0007`, application-defined triggers):

* `source_snapshots`: `BEFORE UPDATE` and `BEFORE DELETE` raise `source snapshots are immutable`.
* `sources`: `BEFORE DELETE` raises `sources cannot be deleted`. `BEFORE UPDATE OF` the provenance and identity
  columns raises `source provenance is immutable`.

These triggers belong to the application; they are not user customisations. A future migration that rebuilds
either table must recreate them.

## 5. Lifecycle

* **Admit:** `POST /projects/{project}/sources` creates the source (`active`, version 1) and snapshot version 1 in
  one `BEGIN IMMEDIATE` transaction. It requires an `active` project (`409` if the project is archived, `404` if
  it is unknown).
* **Capture:** `POST /sources/{source}/snapshots` appends snapshot version n+1. It requires an active source in
  an active project (`409` otherwise).
* **Archive and unarchive:** these need `expected_version` (`409` if stale or already in the target state).
  Archiving blocks new captures. Snapshots remain readable and verifiable.
* There is no delete operation and no snapshot update operation, at any layer.

## 6. Hashing and verification

* **Representation:** the content string submitted in JSON is encoded as UTF-8, with no newline, Unicode or
  whitespace normalisation. Those exact bytes are stored.
* **Digest:** `sha256 = SHA-256(stored bytes)`, as lowercase hex. The caller cannot supply a hash.
* **Verification:** `GET /snapshots/{snapshot}/integrity` recomputes SHA-256 and the length from the stored
  BLOB.
  * It returns `status: "verified"`, or `status: "mismatch"` with both digests and sizes.
  * It never repairs anything.
* **Content endpoint:** `GET /snapshots/{snapshot}/content` verifies first and refuses with `409` on a mismatch,
  so corrupted content is never served as evidence. It returns the content as a JSON string (never as a
  document with an HTML media type), together with its digest.

## 7. API

All routes are under `/api/v1` and use the existing token and Host/Origin protection. Request bodies are strict
(`extra="forbid"`). Validation errors on these routes omit submitted values. Every identifier is a public UUID.

| Method and path | Purpose | Success |
|---|---|---|
| `POST /projects/{project_id}/sources` | Admit a source with its first snapshot | `201`; an idempotent replay returns `200` |
| `GET /projects/{project_id}/sources?status=&limit=&cursor=` | List sources, newest first, with a `created_at~public_id` cursor | `200` |
| `GET /sources/{source_id}` | Source detail with snapshot count and latest snapshot | `200` |
| `POST /sources/{source_id}/archive` and `/unarchive` | Lifecycle (`expected_version`) | `200` |
| `POST /sources/{source_id}/snapshots` | Capture a new snapshot | `201`; replay `200` |
| `GET /sources/{source_id}/snapshots?limit=&after_version=` | Snapshot metadata, oldest first | `200` |
| `GET /snapshots/{snapshot_id}` | Snapshot metadata | `200` |
| `GET /snapshots/{snapshot_id}/integrity` | Recompute and compare the digest | `200` (`verified` or `mismatch`) |
| `GET /snapshots/{snapshot_id}/content` | Verified content | `200`, or `409` if the integrity check fails |

**Errors:** `404` for an unknown project, source or snapshot; `409` for an archived project or source, a stale
version, an idempotency-key conflict or an integrity failure; `422` for invalid input, including credential-like
content and size limits.

## 8. Idempotency and duplicates

* **Idempotency key:** an optional `idempotency_key` in the request body (8–128 characters of
  `[A-Za-z0-9._:-]`).
  * The backend stores the key with a SHA-256 of the canonical request (sorted-key JSON of the validated body
    plus the parent's public ID).
  * A replay with the same key and the same request returns the existing resource with `200` and creates
    nothing.
  * The same key with a different request returns `409`.
  * Keys are global per resource kind: admission keys on `sources`, capture keys on `source_snapshots`.
* **Same URL:** admitting the same URL twice, in the same or another project, creates two independent sources.
  Sources are never merged.
* **Identical content:** capturing content identical to an earlier snapshot creates a new snapshot version with
  the same `sha256`. Each capture is a separate provenance event. Earlier snapshots are never altered.

## 9. Deviations from the Codex blueprint

| Blueprint | This batch | Reason |
|---|---|---|
| Fetch job with SSRF-hardened URL policy | No fetching | Owner MVP (A1). The fetch boundary is the highest-risk part and is deferred. |
| Snapshot bodies as files under `DATA_ROOT` | BLOB in SQLite, at most 1 MB of text | A3 |
| Candidate, admitted and rejected states | Admission on creation | A4 |
| Extraction artifacts and extractor version | Not implemented | Content is stored as captured; extraction is deferred |
| Rights and terms notes, freshness | Not implemented | Deferred to research-package work |

## 10. Out of scope

Automatic fetching, crawling and search integrations; browser automation; file uploads and binary content;
extraction; AI summaries, credibility scoring and fact checking; research packages and findings; approvals;
scripts; media; publishing.

## 11. Acceptance criteria

1. Admitting a source to an active project creates the source and snapshot version 1 atomically. A failed
   validation leaves no rows.
2. The stored bytes equal the UTF-8 encoding of the submitted content. `sha256` and `size_bytes` are computed by
   the backend and correct.
3. A capture appends version n+1. Earlier snapshots are unchanged.
4. Snapshot UPDATE and DELETE, and source DELETE, fail at the API (no route) and in SQLite (triggers).
5. Integrity verification detects corrupted content. The content endpoint refuses corrupted content.
6. Idempotent replay creates nothing; a conflicting replay returns `409`. The same URL never merges.
7. Responses contain only public UUIDs, and validation errors never echo content.
8. Migration `0007` upgrades fresh and existing (`0006`) databases without changing existing rows, and its
   downgrade refuses while sources exist.
9. The UI can choose a project, admit a source, list sources, and view snapshot history, integrity and content
   as plain text.
