import { useEffect, useRef } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { isActive, useCancelJob, useJob, useJobLogs, useRetryJob } from "../api/queries";
import { JobStatusBadge } from "./JobStatusBadge";
import { formatTime } from "./JobsTable";

export function JobDetailPage() {
  const { jobId = "" } = useParams();
  const navigate = useNavigate();
  const job = useJob(jobId);
  const active = job.data ? isActive(job.data.status) : true;
  const logs = useJobLogs(jobId, active);
  const cancel = useCancelJob();
  const retry = useRetryJob();
  const logEnd = useRef<HTMLDivElement>(null);

  useEffect(() => {
    logEnd.current?.scrollIntoView?.({ block: "nearest" });
  }, [logs.lines.length]);

  if (job.isError) {
    return (
      <section className="job-detail-page">
        <div className="page-heading"><div><p className="eyebrow">Execution history</p><h1>Job details</h1></div></div>
        <div className="panel state-panel" role="alert">
          <span className="state-symbol state-symbol-error">!</span>
          <h2>Job could not be loaded</h2>
          <p className="error">The job may no longer be available or the local API may be offline.</p>
          <Link className="button" to="/">Back to the dashboard</Link>
        </div>
      </section>
    );
  }
  const data = job.data;
  if (!data) return <p className="muted">Loading…</p>;

  const canCancel = (data.status === "queued" || data.status === "running") && !data.cancel_requested;
  // A connection test is never retried as the same job: the user starts a new test from the provider page.
  const isProviderTest = data.type === "ai.provider_test";
  const canRetry = (data.status === "failed" || data.status === "cancelled") && !isProviderTest;

  return (
    <section className="job-detail-page">
      <p className="breadcrumb-back"><Link to="/">← Dashboard</Link><span>/</span> Job execution</p>
      <div className="page-heading job-heading">
        <div><p className="eyebrow">Execution history</p><h1>{data.type}</h1><p className="page-subtitle">Inspect the recorded status, attempt history and redacted worker output.</p></div>
        <JobStatusBadge status={data.status} />
      </div>
      <section className="panel job-progress-panel">
      <div className="progress" role="progressbar" aria-valuenow={Math.round(data.progress * 100)} aria-valuemin={0} aria-valuemax={100}>
        <div className="progress-bar" style={{ width: `${Math.round(data.progress * 100)}%` }} />
      </div>
      <p className="muted">
        {Math.round(data.progress * 100)}%{data.progress_note ? ` · ${data.progress_note}` : ""}
        {data.cancel_requested && data.status === "running" ? " · stopping…" : ""}
      </p>
      {data.error && <p className="error">{data.error}</p>}
      {data.status === "needs_verification" && (
        <p className="warning">
          This job was interrupted and may have partly completed. Check the result before doing anything else; it
          is never retried automatically.
        </p>
      )}
      <div className="actions">
        {canCancel && (
          <button type="button" onClick={() => cancel.mutate(data.id)} disabled={cancel.isPending}>
            Cancel job
          </button>
        )}
        {canRetry && (
          <button
            type="button"
            disabled={retry.isPending}
            onClick={() => retry.mutate(data.id, { onSuccess: (created) => navigate(`/jobs/${created.id}`) })}
          >
            Retry as a new job
          </button>
        )}
        {isProviderTest && (data.status === "failed" || data.status === "cancelled") && (
          <span className="muted">
            Connection tests are not retried. Start a new one from the <Link to="/providers">AI Provider Manager</Link>.
          </span>
        )}
        {(cancel.error || retry.error) && <span className="error">{(cancel.error ?? retry.error)?.message}</span>}
      </div>
      </section>
      <section className="panel job-facts-panel">
      <table className="facts">
        <tbody>
          <tr>
            <th>Job ID</th>
            <td>
              <code>{data.id}</code>
            </td>
          </tr>
          <tr>
            <th>Attempts</th>
            <td>
              {data.attempts} of {data.max_attempts} · if interrupted: {data.retry_policy}
            </td>
          </tr>
          <tr>
            <th>Created / started / finished</th>
            <td>
              {formatTime(data.created_at)} / {formatTime(data.started_at)} / {formatTime(data.finished_at)}
            </td>
          </tr>
          {data.retry_of && (
            <tr>
              <th>Retry of</th>
              <td>
                <Link to={`/jobs/${data.retry_of}`}>{data.retry_of}</Link>
              </td>
            </tr>
          )}
          {data.result && (
            <tr>
              <th>Result</th>
              <td>
                <code>{JSON.stringify(data.result)}</code>
              </td>
            </tr>
          )}
        </tbody>
      </table>
      </section>
      <section className="panel job-section-panel">
      <div className="panel-header"><div><span className="panel-kicker">Checkpoint status</span><h2>Steps</h2></div></div>
      {data.steps.length === 0 ? (
        <p className="muted">No steps yet.</p>
      ) : (
        <table className="facts">
          <tbody>
            {data.steps.map((step) => (
              <tr key={step.name}>
                <th>{step.name}</th>
                <td>
                  {step.status === "running" && !active ? "stopped before it finished" : step.status}
                  {step.output_path ? ` · ${step.output_path}` : ""}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      </section>
      <section className="panel job-section-panel">
      <div className="panel-header"><div><span className="panel-kicker">Redacted worker output</span><h2>Log</h2></div></div>
      {logs.error && <p className="error">{logs.error}</p>}
      <div className="log" aria-label="Job log">
        {logs.lines.map((line) => (
          <div key={line.id} className={`log-line log-${line.level}`}>
            <span className="muted">{new Date(line.ts).toLocaleTimeString()}</span> {line.message}
          </div>
        ))}
        <div ref={logEnd} />
      </div>
      </section>
    </section>
  );
}
