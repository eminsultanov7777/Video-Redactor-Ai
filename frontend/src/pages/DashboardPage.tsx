import { useDashboard, useHealth } from "../api/queries";
import { JobsTable } from "./JobsTable";
import { StatusBadge } from "./StatusBadge";

export function DashboardPage() {
  const health = useHealth();
  const dashboard = useDashboard();
  const data = dashboard.data;

  const apiLabel = health.isError ? "API unreachable" : health.data ? `API ok · v${health.data.version}` : "Checking…";
  const apiOk = health.isError ? false : health.data ? health.data.status === "ok" : undefined;
  const workerLabel = dashboard.isError
    ? "Status unavailable"
    : data === undefined
      ? "Checking…"
      : data.worker.online
        ? "Worker online"
        : "Worker offline";

  const counters: { label: string; value: number | undefined; tone?: string }[] = [
    { label: "Running", value: data?.counts.running },
    { label: "Queued", value: data?.counts.queued },
    { label: "Failed (24 h)", value: data?.counts.failed_recent, tone: "bad" },
    { label: "Needs verification", value: data?.counts.needs_verification, tone: "warn" },
  ];

  return (
    <section>
      <h1>Dashboard</h1>
      <div className="cards">
        <article className="card">
          <h2>API</h2>
          <StatusBadge ok={apiOk} label={apiLabel} />
        </article>
        <article className="card">
          <h2>Worker</h2>
          <StatusBadge ok={dashboard.isError ? false : data?.worker.online} label={workerLabel} />
          {data?.worker.last_seen_at && (
            <p className="muted">Last heartbeat {new Date(data.worker.last_seen_at).toLocaleTimeString()}</p>
          )}
        </article>
      </div>
      <div className="cards counters" aria-label="Job counters">
        {counters.map((counter) => (
          <article key={counter.label} className={`card counter ${counter.value ? (counter.tone ?? "") : ""}`}>
            <div className="counter-value">{counter.value ?? "–"}</div>
            <div className="muted">{counter.label}</div>
          </article>
        ))}
      </div>
      <h2>Recent jobs</h2>
      {dashboard.isError && <p className="error">Jobs are unavailable.</p>}
      {data && <JobsTable jobs={data.recent_jobs} />}
    </section>
  );
}
