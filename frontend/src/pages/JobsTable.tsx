import { Link } from "react-router";
import type { Job } from "../api/client";
import { JobStatusBadge } from "./JobStatusBadge";

export const formatTime = (value: string | null | undefined) =>
  value ? new Date(value).toLocaleString() : "—";

export function JobsTable({ jobs }: { jobs: Job[] }) {
  if (jobs.length === 0) return <p className="muted">No jobs yet.</p>;
  return (
    <table className="facts jobs">
      <thead>
        <tr>
          <th>Job</th>
          <th>Status</th>
          <th>Progress</th>
          <th>Created</th>
        </tr>
      </thead>
      <tbody>
        {jobs.map((job) => (
          <tr key={job.id}>
            <td>
              <Link to={`/jobs/${job.id}`}>{job.type}</Link>
            </td>
            <td>
              <JobStatusBadge status={job.status} />
            </td>
            <td>{Math.round(job.progress * 100)}%</td>
            <td>{formatTime(job.created_at)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
