import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { Link } from "react-router";
import {
  saveProviderKey,
  useAiProviders,
  useRemoveKey,
  useSetProviderEnabled,
  useStartProviderTest,
} from "../../api/aiQueries";
import type { AiProvider } from "../../api/client";
import { isActive, useCancelJob, useJob } from "../../api/queries";
import { JobStatusBadge } from "../JobStatusBadge";
import { formatTime } from "../JobsTable";
import { errorCategoryLabel, withoutSecret } from "./format";

function LastTest({ provider }: { provider: AiProvider }) {
  if (provider.last_test_status === null) return <span className="badge badge-neutral">Not tested</span>;
  if (provider.last_test_status === "succeeded")
    return <span className="badge badge-ok">Last test passed · {formatTime(provider.last_tested_at)}</span>;
  return (
    <span className="badge badge-bad">
      Last test failed ({errorCategoryLabel(provider.last_test_error_code)}) · {formatTime(provider.last_tested_at)}
    </span>
  );
}

function EnableToggle({ provider }: { provider: AiProvider }) {
  const toggle = useSetProviderEnabled();
  return (
    <div className="actions">
      <button
        type="button"
        disabled={toggle.isPending}
        onClick={() => toggle.mutate({ id: provider.id, enabled: !provider.enabled })}
      >
        {toggle.isPending ? "Saving…" : provider.enabled ? "Disable provider" : "Enable provider"}
      </button>
      {toggle.error && <span className="error">{toggle.error.message}</span>}
    </div>
  );
}

/**
 * Write-only key entry. The key lives only in this input's state until the request finishes and is
 * cleared when the request finishes (success or failure); it is never prefilled, cached, stored in the browser or shown in messages.
 */
function KeyForm({ provider }: { provider: AiProvider }) {
  const client = useQueryClient();
  const inputId = useId();
  const [value, setValue] = useState("");
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);
  const [confirmRemove, setConfirmRemove] = useState(false);
  const remove = useRemoveKey();

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const key = value;
    if (!key) return;
    setSaving(true);
    setMessage(null);
    try {
      await saveProviderKey(provider.id, key);
      setValue("");
      setMessage({ ok: true, text: provider.key_configured ? "Key replaced." : "Key saved." });
    } catch (exc) {
      setValue(""); // do not keep a key that was not saved; the user pastes it again
      const text = exc instanceof Error ? exc.message : "The key could not be saved.";
      setMessage({ ok: false, text: withoutSecret(`The key could not be saved: ${text}`, key) });
    } finally {
      setSaving(false);
      void client.invalidateQueries({ queryKey: ["ai"] });
    }
  };

  return (
    <div className="key-form">
      <form onSubmit={(event) => void submit(event)} className="actions" autoComplete="off">
        <label htmlFor={inputId}>{provider.key_configured ? "Replace API key" : "Add API key"}</label>
        <input
          id={inputId}
          type="password"
          name={`${provider.id}-api-key`}
          value={value}
          onChange={(event) => setValue(event.target.value)}
          autoComplete="new-password"
          spellCheck={false}
          maxLength={512}
          placeholder={provider.key_configured ? "Paste a new key" : "Paste your key"}
          data-1p-ignore
        />
        <button type="submit" disabled={saving || value.length === 0}>
          {saving ? "Saving…" : provider.key_configured ? "Replace key" : "Save key"}
        </button>
      </form>
      {provider.key_configured && !confirmRemove && (
        <div className="actions">
          <button type="button" className="danger" onClick={() => setConfirmRemove(true)}>
            Remove key
          </button>
        </div>
      )}
      {confirmRemove && (
        <div className="confirm" role="alertdialog" aria-label="Confirm key removal">
          <p>
            Remove the {provider.display_name} API key from Windows Credential Manager? The provider cannot be used
            until a new key is added.
          </p>
          <div className="actions">
            <button
              type="button"
              className="danger"
              disabled={remove.isPending}
              onClick={() =>
                remove.mutate(provider.id, {
                  onSuccess: () => setMessage({ ok: true, text: "Key removed." }),
                  onSettled: () => setConfirmRemove(false),
                })
              }
            >
              {remove.isPending ? "Removing…" : "Yes, remove key"}
            </button>
            <button type="button" onClick={() => setConfirmRemove(false)} disabled={remove.isPending}>
              Keep key
            </button>
          </div>
        </div>
      )}
      {remove.error && <p className="error">The key could not be removed: {remove.error.message}</p>}
      {message && (
        <p className={message.ok ? "success" : "error"} role="status">
          {message.text}
        </p>
      )}
    </div>
  );
}

function TestJob({ jobId, onFinished }: { jobId: string; onFinished: () => void }) {
  const job = useJob(jobId);
  const cancel = useCancelJob();
  const status = job.data?.status;
  const finished = status !== undefined && !isActive(status);
  const notified = useRef(false);

  useEffect(() => {
    if (finished && !notified.current) {
      notified.current = true;
      onFinished();
    }
  }, [finished, onFinished]);

  if (job.isError) return <p className="error">The test job could not be loaded.</p>;
  return (
    <div className="test-job" aria-live="polite">
      <span>
        Test job <Link to={`/jobs/${jobId}`}>{jobId}</Link>
      </span>{" "}
      {job.data ? <JobStatusBadge status={job.data.status} /> : <span className="muted">Loading…</span>}
      {job.data?.error && <p className="error">{job.data.error}</p>}
      {job.data && (job.data.status === "queued" || job.data.status === "running") && !job.data.cancel_requested && (
        <button type="button" onClick={() => cancel.mutate(jobId)} disabled={cancel.isPending}>
          Cancel test
        </button>
      )}
      {job.data?.cancel_requested && job.data.status === "running" && <span className="muted"> stopping…</span>}
    </div>
  );
}

function ConnectionTest({ provider }: { provider: AiProvider }) {
  const client = useQueryClient();
  const start = useStartProviderTest();
  const [jobId, setJobId] = useState<string | null>(null);
  const running = start.isPending;
  const blocked = !provider.enabled ? "Enable the provider first." : !provider.key_configured ? "Add an API key first." : null;

  return (
    <div>
      <p className="muted">
        Checks that {provider.display_name} accepts the configured key, with one metadata request and no text
        generation. It does not check whether each model is available.
      </p>
      <div className="actions">
        <button
          type="button"
          disabled={running || blocked !== null}
          onClick={() => start.mutate(provider.id, { onSuccess: (created) => setJobId(created.job_id) })}
        >
          {running ? "Starting…" : jobId ? "Run a new test" : "Test connection"}
        </button>
        {blocked && <span className="muted">{blocked}</span>}
        {start.error && <span className="error">{start.error.message}</span>}
      </div>
      {jobId && (
        <TestJob
          key={jobId}
          jobId={jobId}
          onFinished={() => void client.invalidateQueries({ queryKey: ["ai", "providers"] })}
        />
      )}
    </div>
  );
}

function ProviderCard({ provider }: { provider: AiProvider }) {
  return (
    <article className="card provider" aria-labelledby={`provider-${provider.id}`}>
      <header className="provider-header">
        <h2 id={`provider-${provider.id}`}>
          {provider.display_name} <code className="muted">{provider.id}</code>
        </h2>
        <div className="badges">
          <span className={`badge ${provider.enabled ? "badge-ok" : "badge-neutral"}`}>
            {provider.enabled ? "Enabled" : "Disabled"}
          </span>
          <span className={`badge ${provider.key_configured ? "badge-ok" : "badge-warn"}`}>
            {provider.key_configured ? "Key configured" : "No key"}
          </span>
          <LastTest provider={provider} />
        </div>
      </header>
      <table className="facts">
        <tbody>
          <tr>
            <th>Key updated</th>
            <td>{formatTime(provider.key_updated_at)}</td>
          </tr>
          <tr>
            <th>Last test</th>
            <td>{provider.last_tested_at ? formatTime(provider.last_tested_at) : "never"}</td>
          </tr>
        </tbody>
      </table>
      <h3>Status</h3>
      <EnableToggle provider={provider} />
      <h3>API key</h3>
      <p className="muted">
        Stored in Windows Credential Manager. It is never shown again, and a successful save does not prove the key
        works: run a connection test.
      </p>
      <KeyForm provider={provider} />
      <h3>Connection test</h3>
      <ConnectionTest provider={provider} />
    </article>
  );
}

export function ProvidersPage() {
  const providers = useAiProviders();
  if (providers.isError) return <p className="error">Providers are unavailable: {providers.error.message}</p>;
  if (!providers.data) return <p className="muted">Loading providers…</p>;
  if (providers.data.length === 0) return <p className="muted">No AI providers are registered.</p>;
  return (
    <div className="provider-list">
      {providers.data.map((provider) => (
        <ProviderCard key={provider.id} provider={provider} />
      ))}
    </div>
  );
}
