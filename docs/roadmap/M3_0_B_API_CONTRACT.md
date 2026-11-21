# M3.0-B API Contract — Sources, Research Packages, Content Plans, Approvals

**Status:** contract for parallel work. The backend owner is Claude on `feature/m3-0-b-backend`; the frontend owner is
Codex. This document is authoritative for paths, schemas and semantics. Any change is announced by a new commit to
this file on the backend branch.

**Basis:** `docs/roadmap/M3_ARCHITECTURE_AND_PRODUCT_BLUEPRINT.md`: §7 (Research Studio), §8 (human gates), §9 (entities
and integrity) and §10 (M3.0 deliverables and acceptance). M3.0 works without any AI provider call.

## 0. Conventions

* **Base path:** every route is under `/api/v1`. The existing local protections apply: `X-Studio-Token`, Host and Origin
  checks, and `application/json` bodies for writes.
* **Identifiers:** every `id` and `*_id` field is a **public UUID** (canonical lowercase). Internal database keys never
  appear. A non-UUID in a path returns `422`.
* **Strict bodies:** unknown request fields return `422`. Validation errors on these routes contain only `type`, `loc`
  and `msg`; submitted values are never echoed.
* **Times:** ISO-8601 UTC (`2026-11-22T10:00:00.000000Z`). Input times must carry a timezone.
* **Unknown metadata:** values that are not known are `null`, never invented.
* **Errors:** a JSON `{"detail": "<message>"}`, using these statuses:

| Status | Meaning |
|---|---|
| `404` | Unknown project, source, snapshot, package, version, claim or plan |
| `409` | Wrong state: an archived project or source, a stale `expected_version`, an `expected_sha256` mismatch, approving a stale or superseded version, an unmet gate (unapproved package, unresolved critical claim), idempotency-key reuse, or a failed integrity check |
| `422` | Invalid input: schema, size, URL, MIME/content mismatch, locator, credential-like value |

* **Pagination:** list routes take `limit` (1–200, default 50) and an opaque `cursor`, and return `next_cursor`
  (`null` on the last page). Newest first unless stated otherwise.
* **Idempotency:** an optional body field `idempotency_key` (8–128 characters of `[A-Za-z0-9._:-]`). A replay with the
  same body returns the original resource with `200`; reusing the key with a different body returns `409`.

## 1. Sources and snapshots

### Source lifecycle
`active` → `archived` → `active`, through explicit actions with `expected_version`. Sources are never deleted, and
their provenance fields never change after admission. Archiving blocks new snapshots, but existing snapshots stay
readable, verifiable and citable.

### Snapshot lifecycle
Snapshots are append-only versions 1, 2, 3, ... per source and are immutable: there is no update or delete. The
content is stored as a private file under `DATA_ROOT`, written create-only so nothing is ever overwritten. The
database holds the metadata and `sha256` (computed by the backend over the exact stored bytes). Every read
re-verifies the hash. Nothing is fetched: a URL is provenance only, and automatic retrieval is limited to an
explicit feed allowlist, which is **empty** in M3.0.

### `POST /projects/{project_id}/sources` → `201 AdmissionOut` (replay `200`)
Admits a source and creates its snapshot version 1 atomically. Requires an active project.

```json
{
  "kind": "url",
  "title": "Newswire: Trailer 2",
  "url": "https://www.rockstargames.com/newswire/article/example",
  "source_category": "official",
  "rights_status": "public_reference",
  "terms_note": null,
  "publisher": "Rockstar Games",
  "author": null,
  "published_on": "2026-05-06",
  "idempotency_key": "admit-2026-11-22-0001",
  "snapshot": {
    "content_type": "text/html",
    "text": "<html>…captured page as you saved it…</html>",
    "content_base64": null,
    "original_filename": null,
    "retrieved_at": "2026-11-22T09:58:00Z",
    "capture_note": "Saved from browser"
  }
}
```

| Field | Rules |
|---|---|
| `kind` | `url` (requires `url`), `text`, or `file` (requires `snapshot.content_base64`) |
| `title` | 1–300 characters |
| `url` | `null`, or an absolute lowercase `http://` or `https://` URL of at most 2,048 characters, with no user info |
| `source_category` | `official`, `licensed`, `user_provided`, `secondary`, `unknown` |
| `rights_status` | `unknown`, `public_reference`, `licensed`, `user_owned`, `restricted` |
| `terms_note`, `publisher`, `author` | `null`, or a bounded string |
| `published_on` | `null` or `YYYY-MM-DD` |
| `snapshot.content_type` | **Text types** `text/plain`, `text/markdown`, `text/html`, `application/json`: use `text`; content must be valid UTF-8 with no NUL. **File types** `application/pdf`, `image/png`, `image/jpeg`: use `content_base64`; the leading bytes must match the type (`%PDF-`, PNG signature, `FF D8 FF`). Exactly one of `text` and `content_base64`. |
| Size limits | Text at most 1,000,000 UTF-8 bytes; files at most 10,000,000 bytes after decoding |
| `original_filename` | Display only, at most 255 characters, never used as a path. Path separators, `..` and reserved names are refused. |
| `retrieved_at` | Optional; when you obtained the capture. It must have a timezone and not be in the future. |
| Credentials | A credential-like value in any text field or text content returns `422` |

**`AdmissionOut`** = `{ "source": SourceDetailOut, "snapshot": SnapshotOut }`

**`SourceOut`:** `id`, `project_id`, `kind`, `title`, `url`, `source_category`, `rights_status`, `terms_note`,
`publisher`, `author`, `published_on`, `origin_policy` (`manual`), `status` (`active` or `archived`), `version`,
`created_at`, `updated_at`, `archived_at`.

**`SourceDetailOut`** = `SourceOut` + `snapshot_count`, `latest_snapshot` (`SnapshotOut` or `null`).

**`SnapshotOut`:** `id`, `source_id`, `version`, `captured_at`, `capture_method` (`manual_text` or `manual_file`),
`content_type`, `size_bytes`, `sha256`, `original_filename`, `retrieved_at`, `capture_note`, `is_latest`. File paths are
never returned.

### Other source and snapshot routes

| Method and path | Body | Response |
|---|---|---|
| `GET /projects/{project_id}/sources?status=&limit=&cursor=` | — | `{sources: SourceOut[], next_cursor}` |
| `GET /sources/{source_id}` | — | `SourceDetailOut` |
| `POST /sources/{source_id}/archive` | `{expected_version}` | `SourceDetailOut` |
| `POST /sources/{source_id}/unarchive` | `{expected_version}` | `SourceDetailOut` |
| `POST /sources/{source_id}/snapshots` | `SnapshotIn` (the `snapshot` object above) + `idempotency_key?` | `201 SnapshotOut` (replay `200`); `409` if the source or project is archived |
| `GET /sources/{source_id}/snapshots?limit=&after_version=` | — | `{snapshots: SnapshotOut[], next_after_version}`, oldest first |
| `GET /snapshots/{snapshot_id}` | — | `SnapshotOut` |
| `GET /snapshots/{snapshot_id}/integrity` | — | `{snapshot_id, status: "verified" or "mismatch" or "missing", recorded_sha256, computed_sha256 (or null), recorded_size_bytes, computed_size_bytes (or null)}` |
| `GET /snapshots/{snapshot_id}/content` | — | `{snapshot: SnapshotOut, encoding: "utf-8" or "base64", content}`. It is verified first and returns `409` on a mismatch or missing file. Content is untrusted: show text as plain text and never render it as HTML. |

## 2. Research packages, claims and evidence

### Package identity and versions
A package belongs to a project and has a `title`. Each **version** is an immutable, complete statement of the research:
`topic`, `summary` and an ordered list of **claims**, each with its **evidence**. A change means creating a new version.
`content_sha256` is SHA-256 over the canonical JSON of the version (§4), including every cited snapshot's
`sha256`.

### Claims
A claim has a `statement` (1–1,000 characters), a `criticality` (`low`, `medium`, `high` or `critical`) and a
`disposition` (`unresolved`, `supported`, `contradicted` or `opinion`).
* `supported` requires at least one `supports` evidence item, and `contradicted` requires at least one `contradicts`
  item. These checks are deterministic; no model sets dispositions in M3.0.

### Evidence
Each evidence item names a `snapshot_id` from the **same project**, a `relation` (`supports`, `contradicts` or
`context`) and a locator. The cited snapshot must verify at the time it is cited.

| `locator_type` | `locator` | Valid when |
|---|---|---|
| `text_quote` | the exact quoted text, at most 2,000 characters | the snapshot is a text type and contains the quote exactly |
| `char_range` | `"<start>:<end>"` | it is a text type and `0 ≤ start < end ≤` the length of the decoded text |
| `page` | `"<n>"` | the snapshot is `application/pdf` and `n ≥ 1` |
| `section` | a heading or label, at most 200 characters | any snapshot |

`excerpt_sha256` is computed for `text_quote` and `char_range`; the caller never supplies it.

### Routes

| Method and path | Body | Response |
|---|---|---|
| `POST /projects/{project_id}/research-packages` | `{title}` | `201 PackageOut` (active project only) |
| `GET /projects/{project_id}/research-packages?limit=&cursor=` | — | `{packages: PackageOut[], next_cursor}` |
| `GET /research-packages/{package_id}` | — | `PackageDetailOut` |
| `POST /research-packages/{package_id}/versions` | `PackageVersionIn` | `201 PackageVersionOut` |
| `GET /research-packages/{package_id}/versions?limit=&cursor=` | — | `{versions: PackageVersionSummaryOut[], next_cursor}`, newest first |
| `GET /research-package-versions/{version_id}` | — | `PackageVersionOut` |
| `GET /claims/{claim_id}` | — | `ClaimOut` (with evidence, `package_version_id` and `package_id`) |
| `POST /research-package-versions/{version_id}/approve` | `{expected_sha256, note?}` | `PackageVersionOut` |
| `POST /research-package-versions/{version_id}/reject` | `{expected_sha256, note?}` | `PackageVersionOut` |

**`PackageVersionIn`:**
```json
{
  "topic": "What Trailer 2 confirms about Vice City wildlife",
  "summary": "Optional, at most 20,000 characters",
  "claims": [
    {
      "statement": "Trailer 2 shows alligators in Leonida",
      "criticality": "high",
      "disposition": "supported",
      "evidence": [
        {"snapshot_id": "…uuid…", "relation": "supports", "locator_type": "text_quote", "locator": "alligators"}
      ]
    }
  ]
}
```
Limits: 0–200 claims, and 0–20 evidence items per claim.

**`PackageOut`:** `id`, `project_id`, `title`, `created_at`, `version_count`, `latest_version_id` (or `null`).

**`PackageDetailOut`** = `PackageOut` + `latest_version` (`PackageVersionSummaryOut` or `null`).

**`PackageVersionSummaryOut`:** `id`, `package_id`, `version`, `topic`, `content_sha256`, `claim_count`,
`unresolved_critical_count`, `created_at`, `review` (`ReviewOut`).

**`PackageVersionOut`** = summary + `summary`, `claims: ClaimOut[]`, `approvals: ApprovalOut[]` (oldest first).

**`ClaimOut`:** `id`, `ordinal`, `statement`, `criticality`, `disposition`, `evidence: EvidenceOut[]`.

**`EvidenceOut`:** `id`, `snapshot_id`, `source_id`, `snapshot_sha256` (the hash recorded when it was cited),
`relation`, `locator_type`, `locator`, `excerpt_sha256` (or `null`), `snapshot_is_latest`.

## 3. Content plans

A content plan belongs to a project and has a `title`. Each **version** is immutable and references exactly one
research package version.
* **Creating** a plan version requires that package version to be effectively **approved** (§4): approved, not stale,
  not superseded. Otherwise the request returns `409`.

| Method and path | Body | Response |
|---|---|---|
| `POST /projects/{project_id}/content-plans` | `{title}` | `201 PlanOut` |
| `GET /projects/{project_id}/content-plans?limit=&cursor=` | — | `{plans: PlanOut[], next_cursor}` |
| `GET /content-plans/{plan_id}` | — | `PlanDetailOut` |
| `POST /content-plans/{plan_id}/versions` | `PlanVersionIn` | `201 PlanVersionOut` |
| `GET /content-plans/{plan_id}/versions?limit=&cursor=` | — | `{versions: PlanVersionOut[], next_cursor}` |
| `GET /content-plan-versions/{version_id}` | — | `PlanVersionOut` |
| `POST /content-plan-versions/{version_id}/approve` | `{expected_sha256, note?}` | `PlanVersionOut` |
| `POST /content-plan-versions/{version_id}/reject` | `{expected_sha256, note?}` | `PlanVersionOut` |

**`PlanVersionIn`:** `research_package_version_id`, `format` (`short` or `long_form`), `angle` (1–500), `hook` (or
`null`, at most 500), `audience_promise` (or `null`, at most 500), `outline` (1–20,000).

**`PlanOut`:** `id`, `project_id`, `title`, `created_at`, `version_count`, `latest_version_id`.

**`PlanDetailOut`** = `PlanOut` + `latest_version`.

**`PlanVersionOut`:** `id`, `plan_id`, `version`, `research_package_version_id`, `format`, `angle`, `hook`,
`audience_promise`, `outline`, `content_sha256`, `created_at`, `review: ReviewOut`, `approvals: ApprovalOut[]`.

## 4. Approvals, versions and stale state

* **`ApprovalOut`:** `id`, `decision` (`approved` or `rejected`), `target_sha256`, `reviewer` (`local_user`), `note`
  (or `null`), `decided_at`.
* **Append-only:** approvals are never edited or deleted. A later decision on the same version is a new record, and
  the latest record is the human decision.
* **Bound to exact content:** an approve or reject request must send `expected_sha256` equal to the version's
  `content_sha256`, otherwise `409`. The stored approval records that hash.
* **`ReviewOut`:** `{state, is_latest, decided_at, stale_reasons: string[]}`, computed on every read, so it never
  silently stays approved.

The state is resolved in this order of precedence: `rejected`, then `stale`, then `approved`, then `draft`.

| `state` | When |
|---|---|
| `rejected` | The latest human decision is `rejected`. This takes precedence over staleness. |
| `stale` | `stale_reasons` is not empty: upstream content changed, or the version was superseded, so any earlier approval no longer counts |
| `approved` | The latest decision is `approved` and there are no stale reasons |
| `draft` | No decision yet and no stale reasons |

* **Stale rules:**
  * A package version is **stale** if any cited snapshot is no longer the latest snapshot of its source.
  * A package version is **superseded** (`is_latest: false`, stale reason `newer package version exists`) when a newer
    version of the same package exists. A superseded version cannot be approved, and an earlier approval of it no
    longer counts as `approved`.
  * A plan version is **stale** if its research package version is stale, superseded, or no longer effectively
    approved, or if a newer version of the same plan exists.
* **Gates (`409` when not met):**
  * Approving a package version: it must be the latest version, not stale, and have no claim with
    `criticality = critical` and `disposition = unresolved`.
  * Creating or approving a plan version: its package version must be effectively `approved`, and the plan version
    must be the latest version and not stale.
  * Rejecting: allowed for any version, recording the human's decision.
  * Archived project: no new packages, plans, versions or decisions (`409`).
* **Canonical hash:** `content_sha256` is the SHA-256 of UTF-8 JSON with sorted keys, compact separators and
  `ensure_ascii=false`, over:
  * **package version:** `{"kind": "research_package_version", "package_id", "version", "topic", "summary",
    "claims": [{"ordinal", "statement", "criticality", "disposition", "evidence": [{"snapshot_id",
    "snapshot_sha256", "relation", "locator_type", "locator", "excerpt_sha256"}]}]}`;
  * **plan version:** `{"kind": "content_plan_version", "plan_id", "version", "research_package_version_id",
    "research_package_version_sha256", "format", "angle", "hook", "audience_promise", "outline"}`.

## 5. Out of scope in M3.0

AI agents and any model call, URL fetching (the feed allowlist is empty), extraction, scripts, footage, timeline, FFmpeg
and publishing.
