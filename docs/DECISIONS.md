# Architecture Decision Records

| ADR | Title | Status | Date |
|---|---|---|---|
| ADR-001 | Pivot to GTA VI Media Studio | Accepted | 2026-11-20 |
| ADR-002 | Interchangeable AI provider adapters | Accepted | 2026-11-20 |
| ADR-003 | Synchronous database access and the database as job queue | Accepted | 2026-11-20 |
| ADR-004 | Per-installation credential ownership outside the data root | Accepted | 2026-11-21 |

## ADR-001: Pivot to GTA VI Media Studio

* **Context:** The Phase 0 design (autonomous content factory, Telegram review
  gate, versioned research packages and plans, a 21-state job FSM, an event
  outbox for a 3D "Agent City") was specified in detail but only partly built.
  An independent audit (2026-11-17) found the separately developed database
  (DB-02) and checkpoint (CHK-07) branches unintegrated and found a destructive
  workspace cleanup defect (FS-03 deleted verified staged files).
* **Decision:** Build a local-first, single-user web application with one
  backend and one database (see [ARCHITECTURE.md](ARCHITECTURE.md)). Reuse
  existing code only where it supports this architecture and keeps its tests:
  * reused: atomic file writes, Windows Job Object process supervision,
    single-instance lock, interpreter guard, power management, log secret
    redaction, the SQLite PRAGMA configuration;
  * not reused: the DB-02 schema, FSM, status register, eligibility guard,
    outbox and revisions; CHK-07 carry-forward; the FS-03 automatic cleanup;
    mandatory host qualification at startup (replaced by a diagnostics page);
    the Telegram review gate.
* **Consequences:** The Phase 0 documents are archived under
  `docs/archive/phase0/`. The old branches remain unchanged as reference.
  Deferred features are listed in ARCHITECTURE §7.

## ADR-002: Interchangeable AI provider adapters

* **Context:** The Phase 0 rule was one configured runtime provider. The
  studio must let the user choose Gemini, OpenRouter and later Ollama.
* **Decision:** Services call one `AIGateway`; providers implement a common
  adapter interface (`list_models`, `health_check`, `generate`). OpenRouter and
  Ollama share an OpenAI-compatible adapter. Model choice is configured per
  purpose and format. Fallback to another provider happens only when the user
  enabled it, because it changes cost and quality. Every call is recorded
  with tokens, cost and latency; secrets are never recorded.
* **Consequences:** Supersedes the Phase 0 single-provider rule. Implemented
  in M2.

## ADR-003: Synchronous database access and the database as job queue

* **Context:** The API and the worker are separate processes sharing one
  SQLite file. Phase 0 used async SQLAlchemy with an in-process serialized
  writer, which does not serialize across processes.
* **Decision:** Use synchronous SQLAlchemy 2.0 in both processes. Writes use
  `BEGIN IMMEDIATE`, WAL mode and a busy timeout; transactions stay short and
  are never held during media or AI work. The `jobs` table is the queue (M1).
* **Consequences:** FastAPI runs database-bound routes in its thread pool.
  No Celery or Redis.

## ADR-004: Per-installation credential ownership outside the data root

* **Context:** API keys live in Windows Credential Manager, keyed by a credential namespace stored in the
  installation's SQLite database. A copied data folder therefore carried the same namespace, and two
  installations could replace, remove or clean up each other's keys. The earlier shared v1 key format had
  no owner at all.
* **Decision:** A per-user ownership registry in `HKCU\Software\GTA6MediaStudio\CredentialOwnership`,
  outside the copyable data folder, maps each namespace (and the legacy v1 format) to one canonical data
  root.
  * Claims run under a per-user `Global\` mutex, verified as owned by the user, and are confirmed by
    reading them back.
  * The standard location claims its existing namespace automatically. Every other ambiguity is resolved
    only by explicit, confirmed user actions, never by start order.
  * Credentials are usable only by the owner.
* **Consequences:** A copy must register independently and re-enter its keys. A moved installation needs an
  explicit transfer. Missing or damaged metadata fails closed. No credential is ever deleted
  automatically. Destructive cleanup stays disabled by default until cross-session verification of the lock
  has passed.
