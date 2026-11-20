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
      <section>
        <h1>Job</h1>
        <p className="error">This job could not be loaded.</p>
        <Link to="/">Back to the dashboard</Link>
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
    <section>
      <p>
        <Link to="/">← Dashboard</Link>
      </p>
      <h1>
        {data.type} <JobStatusBadge status={data.status} />
      </h1>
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
      <h2>Steps</h2>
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
      <h2>Log</h2>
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
  );
}
