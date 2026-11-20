import { useHealth, useWorker } from "../api/queries";
import { StatusBadge } from "./StatusBadge";

export function DashboardPage() {
  const health = useHealth();
  const worker = useWorker();

  const apiLabel = health.isError ? "API unreachable" : health.data ? `API ok · v${health.data.version}` : "Checking…";
  const apiOk = health.isError ? false : health.data ? health.data.status === "ok" : undefined;

  const workerLabel = worker.isError
    ? "Status unavailable"
    : worker.data === undefined
      ? "Checking…"
      : worker.data.online
        ? "Worker online"
        : "Worker offline";
  const workerOk = worker.isError ? false : worker.data?.online;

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
          <StatusBadge ok={workerOk} label={workerLabel} />
          {worker.data?.last_seen_at && (
            <p className="muted">Last heartbeat {new Date(worker.data.last_seen_at).toLocaleTimeString()}</p>
          )}
        </article>
      </div>
      <p className="muted">Jobs, reviews and spending appear here from milestone M1.</p>
    </section>
  );
}
