export interface StudioModule {
  path: string;
  label: string;
  milestone: string;
}

/** The eight product modules, in navigation order (docs/ARCHITECTURE.md §2). */
export const MODULES: StudioModule[] = [
  { path: "/", label: "Dashboard", milestone: "M0" },
  { path: "/research", label: "Research Hub", milestone: "M3" },
  { path: "/providers", label: "AI Provider Manager", milestone: "M2" },
  { path: "/scripts", label: "Script Studio", milestone: "M3" },
  { path: "/production", label: "Production Studio", milestone: "M4" },
  { path: "/review", label: "Review & Publishing", milestone: "M5" },
  { path: "/analytics", label: "Analytics", milestone: "M6" },
  { path: "/settings", label: "Settings & Integrations", milestone: "M0" },
];
