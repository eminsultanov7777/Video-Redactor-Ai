"""Credential inventory and explicit cleanup of unused AI credentials (M2 Batch 8.4).

Two sources of truth are compared: ``ai_providers.secret_ref`` in SQLite (the one
active credential per provider) and the credentials stored under this
application's target prefix in Windows Credential Manager. Nothing is persisted
about the comparison; it is recomputed on every request.

* **Discovery** (:func:`credential_inventory`) only reads. It reports counts and
  timestamps, never credential values, target names or opaque references.
* **Cleanup** (:func:`delete_unused_credentials`) is destructive and runs only as
  an explicitly started ``ai.credential_cleanup`` job. For each unused credential
  of one provider it re-reads the active reference inside a ``BEGIN IMMEDIATE``
  transaction and deletes the credential while that transaction is held, so a key
  activation (which needs the same write lock) cannot commit in between. It never
  deletes:

  * the provider's active credential;
  * a credential written less than :data:`CLEANUP_MIN_AGE` ago, or whose write
    time is unknown (protects a key replacement whose activation has not
    committed yet);
  * a credential of another provider, of a provider this installation does not
    register, or a target that does not parse exactly.

  Cleanup is idempotent: deleting a credential that is already gone succeeds, and
  a second run finds nothing left to delete.

Known limitation: the target prefix is per application, not per data root. A second
studio installation under the same Windows user would see this installation's
credentials as unused, and vice versa.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import exists, select

from app.ai.secrets import SecretListing, SecretStore, StoredReference
from app.db.engine import Database
from app.db.models import AIProvider, Job, utc_now

#: An unused credential younger than this is never deleted: it may belong to a key change whose
#: database activation has not committed yet. Generous, to tolerate clock adjustments.
CLEANUP_MIN_AGE = timedelta(minutes=10)


@dataclass(frozen=True)
class ProviderCredentials:
    provider_id: str
    #: ``none``: no key configured. ``present``: the configured key's credential exists.
    #: ``missing``: a key is configured but its credential is gone (add the key again).
    active: str
    #: Credentials of this provider that are not the configured key.
    unused: int
    #: Of ``unused``: written within :data:`CLEANUP_MIN_AGE` or at an unknown time; cleanup skips them.
    unused_recent: int
    oldest_unused_written_at: datetime | None


@dataclass(frozen=True)
class CredentialInventory:
    providers: tuple[ProviderCredentials, ...]
    #: Well-formed credentials of provider IDs this installation does not register. Never deleted.
    unregistered_provider: int
    #: Targets under the prefix that do not parse exactly. Never deleted.
    unrecognized: int
    checked_at: datetime


@dataclass
class CleanupCounts:
    deleted: int = 0
    skipped_recent: int = 0
    skipped_active: int = 0
    failed: int = 0
    #: True when a cancellation request stopped the cleanup before every candidate was handled.
    cancelled: bool = False


def _is_recent(item: StoredReference, now: datetime) -> bool:
    return item.last_written_at is None or now - item.last_written_at < CLEANUP_MIN_AGE


def _active_refs(database: Database, provider_ids: Iterable[str]) -> dict[str, str | None]:
    ids = tuple(provider_ids)
    with database.read() as session:
        rows = {row.id: row.secret_ref for row in session.execute(
            select(AIProvider.id, AIProvider.secret_ref).where(AIProvider.id.in_(ids)))}
    return {provider_id: rows.get(provider_id) for provider_id in ids}


def credential_inventory(
    database: Database, listing: SecretListing, provider_ids: Iterable[str], *, now: datetime | None = None,
) -> CredentialInventory:
    """Compare the store with the database. Read-only; reveals no reference or value."""
    now = now or utc_now()
    registered = tuple(sorted(provider_ids))
    active = _active_refs(database, registered)
    by_provider: dict[str, list[StoredReference]] = {provider_id: [] for provider_id in registered}
    unregistered = 0
    for item in listing.references:
        if item.reference.provider_id in by_provider:
            by_provider[item.reference.provider_id].append(item)
        else:
            unregistered += 1
    providers = []
    for provider_id in registered:
        stored = by_provider[provider_id]
        active_ref = active[provider_id]
        stored_hex = {item.reference.opaque_id.hex for item in stored}
        unused = [item for item in stored if item.reference.opaque_id.hex != active_ref]
        times = [item.last_written_at for item in unused if item.last_written_at is not None]
        providers.append(ProviderCredentials(
            provider_id=provider_id,
            active="none" if active_ref is None else ("present" if active_ref in stored_hex else "missing"),
            unused=len(unused),
            unused_recent=sum(1 for item in unused if _is_recent(item, now)),
            oldest_unused_written_at=min(times) if times else None,
        ))
    return CredentialInventory(tuple(providers), unregistered, listing.unrecognized, now)


def delete_unused_credentials(
    database: Database, store: SecretStore, provider_id: str, *, job_id: str,
    now: Callable[[], datetime] = utc_now,
) -> CleanupCounts:
    """Delete one provider's unused credentials that are old enough. See the module docstring."""
    counts = CleanupCounts()
    listing = store.list_references()
    candidates = [item for item in listing.references if item.reference.provider_id == provider_id]
    for item in candidates:
        if _is_recent(item, now()):
            counts.skipped_recent += 1
            continue
        with database.write() as session:
            if session.scalar(select(exists().where(Job.id == job_id, Job.cancel_requested == 1))):
                counts.cancelled = True
                return counts
            active_ref = session.scalar(select(AIProvider.secret_ref).where(AIProvider.id == provider_id))
            if active_ref == item.reference.opaque_id.hex:
                counts.skipped_active += 1
                continue
            try:
                store.delete(item.reference)  # idempotent; the write lock blocks a concurrent activation
            except Exception:  # SecretStoreError or anything unexpected: never fatal, never detailed
                counts.failed += 1
                continue
        counts.deleted += 1
    return counts


__all__ = [
    "CLEANUP_MIN_AGE", "CleanupCounts", "CredentialInventory", "ProviderCredentials", "credential_inventory",
    "delete_unused_credentials",
]
