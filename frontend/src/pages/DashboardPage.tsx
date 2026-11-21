import { Link } from "react-router";
import { useDashboard, useHealth } from "../api/queries";
import { JobsTable } from "./JobsTable";
import { StatusBadge } from "./StatusBadge";

export function DashboardPage() {
  const health = useHealth();
  const dashboard = useDashboard();
  const data = dashboard.data;

  const apiLabel = health.isError ? "API unreachable" : health.data ? `API online · v${health.data.version}` : "Checking API…";
  const apiOk = health.isError ? false : health.data ? health.data.status === "ok" : undefined;
  const workerLabel = dashboard.isError
    ? "Worker status unavailable"
    : data === undefined
      ? "Checking worker…"
      : data.worker.online
        ? "Worker online"
        : "Worker offline";

  const counters: { label: string; value: number | undefined; tone?: string; symbol: string }[] = [
    { label: "Running now", value: data?.counts.running, tone: "running", symbol: "◉" },
    { label: "In queue", value: data?.counts.queued, symbol: "↗" },
    { label: "Failed · 24 hours", value: data?.counts.failed_recent, tone: "bad", symbol: "!" },
    { label: "Needs verification", value: data?.counts.needs_verification, tone: "warn", symbol: "?" },
  ];

  return (
    <section className="dashboard">
      <div className="page-heading">
        <div>
          <p className="eyebrow">Workspace overview</p>
          <h1>Dashboard</h1>
          <p className="page-subtitle">
            Your production workspace at a glance. Monitor the local engine, background work and AI tooling.
          </p>
        </div>
        <span className="instance-pill"><span className="local-indicator" aria-hidden="true" /> Local-first studio</span>
      </div>

      <section className="dashboard-hero" aria-label="Studio introduction">
        <div className="hero-copy">
          <span className="hero-label"><span className="local-indicator" aria-hidden="true" /> Production workspace</span>
          <h2 className="hero-title">Build the next GTA VI story.</h2>
          <p className="hero-description">
            Research, planning and script production will live here. The studio foundation is online; the
            Research workspace is the next feature being built.
          </p>
        </div>
        <div className="hero-side-note">
          <span>Current focus</span>
          <strong>M3 · Research foundation</strong>
        </div>
      </section>

      <div className="section-heading">
        <h2>System health</h2>
        <span className="section-caption">Live status from this local instance</span>
      </div>
      <div className="system-grid">
        <article className="system-card">
          <div>
            <div className="system-card-label">Backend API</div>
            <div className="system-card-value">
              <StatusBadge ok={apiOk} label={apiLabel} />
            </div>
            <div className="system-card-meta">FastAPI · local session</div>
          </div>
          <span className="system-mark" aria-hidden="true">⌘</span>
        </article>
        <article className="system-card">
          <div>
            <div className="system-card-label">Background worker</div>
            <div className="system-card-value">
              <StatusBadge ok={dashboard.isError ? false : data?.worker.online} label={workerLabel} />
            </div>
            <div className="system-card-meta">
              {data?.worker.last_seen_at
                ? `Last heartbeat · ${new Date(data.worker.last_seen_at).toLocaleTimeString()}`
                : "Waiting for worker heartbeat"}
            </div>
          </div>
          <span className="system-mark" aria-hidden="true">↻</span>
        </article>
      </div>

      <div className="section-heading">
        <h2>Job activity</h2>
        <span className="section-caption">Queue and recent execution status</span>
      </div>
      <div className="counters" aria-label="Job counters">
        {counters.map((counter) => (
          <article key={counter.label} className={`card counter ${counter.tone ?? ""}`}>
            <span className="panel-kicker">{counter.symbol} &nbsp; {counter.label}</span>
            <div className="counter-value">{counter.value ?? "—"}</div>
            <span className="muted">{counter.value === 1 ? "job" : "jobs"}</span>
          </article>
        ))}
      </div>

      <div className="dashboard-lower">
        <section className="panel">
          <div className="panel-header">
            <div>
              <span className="panel-kicker">Execution history</span>
              <h2>Recent jobs</h2>
            </div>
            <span className="section-caption">Latest activity</span>
          </div>
          {dashboard.isError && <p className="error">Job activity is unavailable. Check the backend connection.</p>}
          {!dashboard.isError && data && data.recent_jobs.length > 0 && <JobsTable jobs={data.recent_jobs} />}
          {!dashboard.isError && data && data.recent_jobs.length === 0 && (
            <div className="empty-state">
              <div className="empty-state-mark" aria-hidden="true">↗</div>
              <strong>No background jobs yet</strong>
              <p>
                When the studio runs a backup, provider check or production task, its progress and history will
                appear here.
              </p>
            </div>
          )}
          {!dashboard.isError && !data && <p className="muted">Loading recent activity…</p>}
        </section>

        <aside className="panel">
          <div className="panel-header">
            <div>
              <span className="panel-kicker">Available now</span>
              <h2>Studio tools</h2>
            </div>
          </div>
          <ul className="readiness-list">
            <li className="readiness-item">
              <span className="readiness-check" aria-hidden="true">✓</span>
              <div>
                <strong>AI Provider Manager</strong>
                <span>Configure Gemini and OpenRouter, manage keys and inspect model usage.</span>
                <span><Link to="/providers">Open AI providers →</Link></span>
              </div>
            </li>
            <li className="readiness-item">
              <span className="readiness-check" aria-hidden="true">✓</span>
              <div>
                <strong>Jobs &amp; worker</strong>
                <span>Monitor background tasks, inspect logs and recover interrupted work.</span>
              </div>
            </li>
            <li className="readiness-item">
              <span className="readiness-check" aria-hidden="true">✓</span>
              <div>
                <strong>Diagnostics &amp; backups</strong>
                <span>Check the local environment and create a verified database backup.</span>
                <span><Link to="/settings">Open settings →</Link></span>
              </div>
            </li>
          </ul>
        </aside>
      </div>
    </section>
  );
}
