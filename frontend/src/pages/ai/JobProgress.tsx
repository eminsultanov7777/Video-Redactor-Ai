import { useEffect, useRef, type ReactNode } from "react";
import { Link } from "react-router";
import type { JobDetail } from "../../api/client";
import { isActive, useCancelJob, useJob } from "../../api/queries";
import { JobStatusBadge } from "../JobStatusBadge";

interface JobProgressProps {
  jobId: string;
  /** Lower-case noun used in labels, e.g. "test" → "Test job …", "Cancel test". */
  noun: string;
  /** Called once when the job reaches a final status (to refresh the data it changed). */
  onFinished: () => void;
  /** Explains a finished job's outcome; the job's safe error text is shown in any case. */
  outcome?: (job: JobDetail) => ReactNode;
}

/**
 * Status of one AI job started from the AI Provider Manager. It polls through the shared jobs API
 * (`useJob`) and cancels through the shared cancel endpoint; there is no separate polling system.
 */
export function JobProgress({ jobId, noun, onFinished, outcome }: JobProgressProps) {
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

  if (job.isError) return <p className="error">The {noun} job could not be loaded.</p>;
  const label = noun.charAt(0).toUpperCase() + noun.slice(1);
  return (
    <div className="test-job" aria-live="polite">
      <span>
        {label} job <Link to={`/jobs/${jobId}`}>{jobId}</Link>
      </span>{" "}
      {job.data ? <JobStatusBadge status={job.data.status} /> : <span className="muted">Loading…</span>}
      {job.data && (job.data.status === "queued" || job.data.status === "running") && !job.data.cancel_requested && (
        <button type="button" onClick={() => cancel.mutate(jobId)} disabled={cancel.isPending}>
          Cancel {noun}
        </button>
      )}
      {job.data?.cancel_requested && job.data.status === "running" && <span className="muted"> stopping…</span>}
      {cancel.error && <span className="error">The {noun} could not be cancelled: {cancel.error.message}</span>}
      {job.data?.error && <p className="error">{job.data.error}</p>}
      {job.data && finished && outcome && <div className="job-outcome">{outcome(job.data)}</div>}
    </div>
  );
}

/** A finished job's result fields, or null; results are untrusted JSON and are read defensively. */
export function resultOf(job: JobDetail): Record<string, unknown> | null {
  const result: unknown = job.result;
  return result !== null && typeof result === "object" && !Array.isArray(result)
    ? (result as Record<string, unknown>)
    : null;
}

export const count = (value: unknown): number => (typeof value === "number" && Number.isFinite(value) ? value : 0);
