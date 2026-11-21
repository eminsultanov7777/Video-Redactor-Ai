import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useState } from "react";
import { useAiCredentialOwnership, useAiCredentials, useStartCredentialCleanup } from "../../api/aiQueries";
import type { AiProvider, AiProviderCredentials, JobDetail } from "../../api/client";
import { formatTime } from "../JobsTable";
import { ConfirmDialog } from "./ConfirmDialog";
import { count, JobProgress, resultOf } from "./JobProgress";

/** Minutes a credential must be old before cleanup may delete it (``CLEANUP_MIN_AGE`` in the backend). */
const MIN_AGE_MINUTES = 10;

const ACTIVE_LABEL: Record<AiProviderCredentials["active"], { text: string; tone: string }> = {
  present: { text: "Configured key stored", tone: "ok" },
  missing: { text: "Configured key missing", tone: "bad" },
  none: { text: "No key configured", tone: "neutral" },
};

const plural = (value: number, one: string, many: string) => `${value} ${value === 1 ? one : many}`;

/** Explains a finished cleanup job from its result counts (never identifiers). */
export function cleanupOutcome(job: JobDetail) {
  if (job.status === "cancelled") {
    return <p>Cancelled. Credentials not yet handled were kept; the job log lists anything removed before.</p>;
  }
  if (job.status !== "succeeded") {
    return <p>Nothing more was removed. The inventory below shows what is stored now.</p>;
  }
  const result = resultOf(job);
  const failed = count(result?.failed);
  return (
    <>
      <p className="success">Removed {plural(count(result?.deleted), "unused credential", "unused credentials")}.</p>
      <ul className="plain muted">
        <li>Kept {count(result?.skipped_recent)} written in the last {MIN_AGE_MINUTES} minutes.</li>
        <li>Kept {count(result?.skipped_unknown_time)} with an unknown write time.</li>
        <li>Kept {count(result?.skipped_active)} that became the configured key.</li>
      </ul>
      {failed > 0 && (
        <p className="error">
          {plural(failed, "credential", "credentials")} could not be removed by Windows Credential Manager. They were
          kept; run the cleanup again to retry.
        </p>
      )}
    </>
  );
}

function ProviderRow({
  item, name, onStarted, running, locked, disabled,
}: {
  item: AiProviderCredentials;
  name: string;
  onStarted: (providerId: string, jobId: string) => void;
  running: boolean;
  /** Ownership unresolved: no destructive action is offered. */
  locked: boolean;
  /** Cleanup is disabled in this release (STUDIO_ENABLE_CREDENTIAL_CLEANUP not set). */
  disabled: boolean;
}) {
  const [confirming, setConfirming] = useState(false);
  const start = useStartCredentialCleanup();
  const active = ACTIVE_LABEL[item.active];
  const kept = item.unused_recent + item.unused_unknown_time;

  return (
    <tr>
      <th scope="row">{name}</th>
      <td>
        <span className={`badge badge-${active.tone}`}>{active.text}</span>
        {item.active === "missing" && <div className="warning">Add the key again on the provider card above.</div>}
        {item.active_legacy && (
          <div className="muted">Stored in the older shared format; it works, and replacing the key moves it.</div>
        )}
      </td>
      <td>{item.unused}</td>
      <td>{item.unused_recent}</td>
      <td>{item.unused_unknown_time}</td>
      <td>{item.oldest_unused_written_at ? formatTime(item.oldest_unused_written_at) : "—"}</td>
      <td>
        {locked ? (
          <span className="muted">Locked until ownership is resolved</span>
        ) : disabled ? (
          <span className="muted">Cleanup is disabled in this release</span>
        ) : item.unused_cleanable > 0 ? (
          <button type="button" className="danger" disabled={running || start.isPending}
                  onClick={() => setConfirming(true)}>
            Clean up {item.unused_cleanable}…
          </button>
        ) : (
          <span className="muted">{item.unused === 0 ? "Nothing to clean up" : `${kept} kept for now`}</span>
        )}
        {start.error && <div className="error">The cleanup could not start: {start.error.message}</div>}
        {confirming && (
          <ConfirmDialog
            title={`Delete unused ${name} credentials?`}
            confirmLabel={start.isPending ? "Starting…" : "Delete unused credentials"}
            cancelLabel="Keep them"
            busy={start.isPending}
            onCancel={() => setConfirming(false)}
            onConfirm={() =>
              start.mutate(item.provider_id, {
                onSuccess: (created) => onStarted(item.provider_id, created.job_id),
                onSettled: () => setConfirming(false),
              })
            }
          >
            <p>
              This permanently deletes {plural(item.unused_cleanable, "unused credential", "unused credentials")} of{" "}
              {name} that this installation stored in Windows Credential Manager more than {MIN_AGE_MINUTES} minutes
              ago. It cannot be undone.
            </p>
            <p>Always kept:</p>
            <ul>
              <li>the configured {name} key;</li>
              <li>credentials written in the last {MIN_AGE_MINUTES} minutes or at an unknown time;</li>
              <li>credentials in the older shared format, which another installation may own;</li>
              <li>other providers' and other installations' credentials.</li>
            </ul>
          </ConfirmDialog>
        )}
      </td>
    </tr>
  );
}

/**
 * Stored-credential inventory with an explicit, confirmed cleanup per provider. Counts only: no key,
 * credential name, reference or namespace is ever shown. Opening the page only reads the inventory.
 */
export function CredentialsPanel({ providers }: { providers: AiProvider[] }) {
  const ownership = useAiCredentialOwnership();
  const owned = ownership.data?.status === "owned";
  const report = useAiCredentials(owned);
  const client = useQueryClient();
  const [cleanup, setCleanup] = useState<{ providerId: string; jobId: string } | null>(null);
  const [running, setRunning] = useState(false);
  const names = new Map(providers.map((provider) => [provider.id, provider.display_name]));
  const refresh = useCallback(() => {
    setRunning(false);
    void client.invalidateQueries({ queryKey: ["ai", "credentials"] });
  }, [client]);

  let body;
  if (!ownership.data && !ownership.isError) {
    body = <p className="muted">Checking credential ownership…</p>;
  } else if (!owned) {
    body = (
      <p className="warning">
        Locked: this installation&apos;s credential ownership is not resolved (see the notice at the top of this
        page). Stored credentials are not listed and cannot be cleaned up until it is.
      </p>
    );
  } else if (report.isError) {
    body = <p className="error">The credential inventory is unavailable: {report.error.message}</p>;
  } else if (!report.data) {
    body = <p className="muted">Checking stored credentials…</p>;
  } else {
    const data = report.data;
    const nothingStored =
      data.providers.every((item) => item.active === "none" && item.unused === 0) &&
      data.legacy_uncertain === 0 && data.unregistered_provider === 0 && data.unrecognized === 0;
    body = (
      <>
        {nothingStored ? (
          <p className="muted">No credentials are stored for this installation.</p>
        ) : (
          <div className="table-scroll">
            <table className="facts credentials">
              <thead>
                <tr>
                  <th scope="col">Provider</th>
                  <th scope="col">Configured key</th>
                  <th scope="col">Unused</th>
                  <th scope="col">Too recent to clean</th>
                  <th scope="col">Unknown write time</th>
                  <th scope="col">Oldest unused</th>
                  <th scope="col">Cleanup</th>
                </tr>
              </thead>
              <tbody>
                {data.providers.map((item) => (
                  <ProviderRow
                    key={item.provider_id}
                    item={item}
                    name={names.get(item.provider_id) ?? item.provider_id}
                    running={running}
                    locked={!owned}
                    disabled={!data.cleanup_enabled}
                    onStarted={(providerId, jobId) => {
                      setRunning(true);
                      setCleanup({ providerId, jobId });
                    }}
                  />
                ))}
              </tbody>
            </table>
          </div>
        )}
        <ul className="plain">
          <li>
            Older shared-format credentials (owner uncertain, never cleaned up): <strong>{data.legacy_uncertain}</strong>
          </li>
          <li>
            Credentials of providers this installation does not know: <strong>{data.unregistered_provider}</strong>
          </li>
          <li>
            Unrecognized entries: <strong>{data.unrecognized}</strong>
          </li>
        </ul>
        {(data.legacy_uncertain > 0 || data.unregistered_provider > 0 || data.unrecognized > 0) && (
          <p className="muted">
            These are never deleted by the studio. If you are sure no other installation uses them, remove them in
            Windows Credential Manager yourself.
          </p>
        )}
        {!data.cleanup_enabled && (
          <p className="muted">
            Removing unused credentials is disabled in this release. The inventory above is read-only; nothing is
            deleted. Unused credentials can stay where they are safely.
          </p>
        )}
        <p className="muted">Checked {formatTime(data.checked_at)}.</p>
      </>
    );
  }

  return (
    <article className="card" aria-labelledby="credentials-heading">
      <header className="provider-header">
        <h2 id="credentials-heading">Stored credentials</h2>
        <button type="button" onClick={() => void report.refetch()} disabled={!owned || report.isFetching}>
          {report.isFetching ? "Refreshing…" : "Refresh"}
        </button>
      </header>
      <p className="muted">
        Compares the keys configured here with what this installation stored in Windows Credential Manager. Unused
        credentials can be left behind when a key change could not finish. Nothing is deleted unless you confirm a
        cleanup.
      </p>
      {body}
      {cleanup && (
        <JobProgress
          key={cleanup.jobId}
          jobId={cleanup.jobId}
          noun="cleanup"
          onFinished={refresh}
          outcome={cleanupOutcome}
        />
      )}
    </article>
  );
}
