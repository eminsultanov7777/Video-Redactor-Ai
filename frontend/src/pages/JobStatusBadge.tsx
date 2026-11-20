import type { JobStatus } from "../api/client";

const LABELS: Record<JobStatus, string> = {
  queued: "Queued",
  running: "Running",
  succeeded: "Succeeded",
  failed: "Failed",
  cancelled: "Cancelled",
  interrupted: "Interrupted",
  needs_verification: "Needs verification",
};

const TONES: Record<JobStatus, "ok" | "bad" | "pending" | "warn" | "neutral"> = {
  queued: "pending",
  running: "pending",
  succeeded: "ok",
  failed: "bad",
  cancelled: "neutral",
  interrupted: "warn",
  needs_verification: "warn",
};

export function JobStatusBadge({ status }: { status: JobStatus }) {
  return <span className={`badge badge-${TONES[status]}`}>{LABELS[status]}</span>;
}
