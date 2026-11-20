"""Credential inventory and explicit cleanup of unused AI credentials (M2 Batch 8.4).

**Namespace and ownership.** Credentials are written under
``GTA6MediaStudio:ai:v2:{namespace}:…``. A store is only built for a namespace this data root
owns according to the per-user ownership registry outside the data root (``app.ai.ownership``),
and enumeration lists only that namespace, so a copied data root never sees, reports or deletes
the original's credentials.

**Legacy credentials** (the shared ``GTA6MediaStudio:ai:v1:…`` format written before
namespaces existed) count as this installation's configured key only for the verified legacy
owner (``SecretListing.legacy_access``). Every other legacy credential is counted as
``legacy_uncertain`` and is never deleted by cleanup. Nothing migrates or removes legacy
credentials automatically.

Two sources of truth are compared: ``ai_providers.secret_ref`` in SQLite (the one
active credential per provider) and Windows Credential Manager. Nothing is persisted
about the comparison; it is recomputed on every request.

* **Discovery** (:func:`credential_inventory`) only reads. It reports counts and
  timestamps, never credential values, target names, namespaces or opaque references.
* **Cleanup** (:func:`delete_unused_credentials`) is destructive and runs only as an
  explicitly started ``ai.credential_cleanup`` job. For each unused credential of one
  provider *in this installation's namespace* it re-reads the active reference inside
  a ``BEGIN IMMEDIATE`` transaction and deletes the namespaced credential while that
  transaction is held, so a key activation (which needs the same write lock) cannot
  commit in between. It never deletes:

  * the provider's active credential;
  * a credential written less than :data:`CLEANUP_MIN_AGE` ago, or whose write time
    is unknown (protects a key replacement whose activation has not committed yet);
  * a legacy credential, a credential of another namespace (it is never listed), of
    another provider or of a provider this installation does not register, or a
    target that does not parse exactly.

  Cleanup is idempotent: deleting a credential that is already gone succeeds, and a
  second run finds nothing left to delete. A cancel request is checked in the same
  transaction before every deletion.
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
    #: True when the configured key is stored in the shared legacy format (it still works;
    #: replacing the key stores it in this installation's namespace).
    active_legacy: bool
    #: This installation's credentials of this provider that are not the configured key.
    unused: int
    #: Of ``unused``: written within :data:`CLEANUP_MIN_AGE`; cleanup keeps them.
    unused_recent: int
    #: Of ``unused``: the store reported no usable write time; cleanup keeps them.
    unused_unknown_time: int
    #: Of ``unused``: what an explicit cleanup would delete now.
    unused_cleanable: int
    oldest_unused_written_at: datetime | None


@dataclass(frozen=True)
class CredentialInventory:
    providers: tuple[ProviderCredentials, ...]
    #: Well-formed credentials in this namespace of provider IDs this installation does not register.
    unregistered_provider: int
    #: Legacy-format credentials that are not this installation's configured key. Never deleted.
    legacy_uncertain: int
    #: Targets under either prefix that do not parse exactly. Never deleted.
    unrecognized: int
    checked_at: datetime


@dataclass
class CleanupCounts:
    deleted: int = 0
    skipped_recent: int = 0
    skipped_unknown_time: int = 0
    skipped_active: int = 0
    failed: int = 0
    #: True when a cancellation request stopped the cleanup before every candidate was handled.
    cancelled: bool = False


def _age_class(item: StoredReference, now: datetime) -> str:
    if item.last_written_at is None:
        return "unknown"
    return "recent" if now - item.last_written_at < CLEANUP_MIN_AGE else "old"


def _active_refs(database: Database, provider_ids: Iterable[str]) -> dict[str, str | None]:
    ids = tuple(provider_ids)
    with database.read() as session:
        rows = {row.id: row.secret_ref for row in session.execute(
            select(AIProvider.id, AIProvider.secret_ref).where(AIProvider.id.in_(ids)))}
    return {provider_id: rows.get(provider_id) for provider_id in ids}


def credential_inventory(
    database: Database, listing: SecretListing, provider_ids: Iterable[str], *, now: datetime | None = None,
) -> CredentialInventory:
    """Compare the store with the database. Read-only; reveals no reference, namespace or value."""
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
    legacy_active: set[tuple[str, str]] = set()
    legacy_uncertain = 0
    for item in listing.legacy:
        key = (item.reference.provider_id, item.reference.opaque_id.hex)
        # Only the verified legacy owner's store may treat a legacy credential as its configured key.
        if listing.legacy_access and active.get(item.reference.provider_id) == key[1]:
            legacy_active.add(key)
        else:
            legacy_uncertain += 1
    providers = []
    for provider_id in registered:
        stored = by_provider[provider_id]
        active_ref = active[provider_id]
        stored_hex = {item.reference.opaque_id.hex for item in stored}
        in_legacy = active_ref is not None and (provider_id, active_ref) in legacy_active
        unused = [item for item in stored if item.reference.opaque_id.hex != active_ref]
        ages = [_age_class(item, now) for item in unused]
        times = [item.last_written_at for item in unused if item.last_written_at is not None]
        providers.append(ProviderCredentials(
            provider_id=provider_id,
            active=("none" if active_ref is None
                    else "present" if active_ref in stored_hex or in_legacy else "missing"),
            active_legacy=in_legacy and active_ref not in stored_hex,
            unused=len(unused),
            unused_recent=ages.count("recent"),
            unused_unknown_time=ages.count("unknown"),
            unused_cleanable=ages.count("old"),
            oldest_unused_written_at=min(times) if times else None,
        ))
    return CredentialInventory(tuple(providers), unregistered, legacy_uncertain, listing.unrecognized, now)


def delete_unused_credentials(
    database: Database, store: SecretStore, provider_id: str, *, job_id: str,
    now: Callable[[], datetime] = utc_now,
) -> CleanupCounts:
    """Delete one provider's unused, old-enough credentials in this namespace. See the module docstring."""
    counts = CleanupCounts()
    listing = store.list_references()
    # Only this installation's namespace; legacy credentials are never candidates.
    candidates = [item for item in listing.references if item.reference.provider_id == provider_id]
    for item in candidates:
        age = _age_class(item, now())
        if age == "unknown":
            counts.skipped_unknown_time += 1
            continue
        if age == "recent":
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
                # Namespaced credential only; idempotent; the write lock blocks a concurrent activation.
                store.delete_owned(item.reference)
            except Exception:  # SecretStoreError or anything unexpected: never fatal, never detailed
                counts.failed += 1
                continue
        counts.deleted += 1
    return counts


__all__ = [
    "CLEANUP_MIN_AGE", "CleanupCounts", "CredentialInventory", "ProviderCredentials", "credential_inventory",
    "delete_unused_credentials",
]
