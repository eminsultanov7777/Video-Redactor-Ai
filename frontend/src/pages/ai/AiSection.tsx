import { NavLink, Outlet } from "react-router";

const TABS = [
  { to: "/providers", label: "Providers", end: true },
  { to: "/providers/models", label: "Models & default", end: false },
  { to: "/providers/usage", label: "Usage & costs", end: false },
];

/** AI Provider Manager: providers and keys, the curated model catalog, and the usage ledger. */
export function AiSection() {
  return (
    <section className="ai-section">
      <div className="page-heading ai-page-heading">
        <div>
          <p className="eyebrow">Model operations</p>
          <h1>AI Provider Manager</h1>
          <p className="page-subtitle">Manage provider access, model readiness and the recorded usage ledger for this local studio.</p>
        </div>
      </div>
      <nav className="tabs" aria-label="AI Provider Manager sections">
        {TABS.map((tab) => (
          <NavLink key={tab.to} to={tab.to} end={tab.end}>
            {tab.label}
          </NavLink>
        ))}
      </nav>
      <Outlet />
    </section>
  );
}
