import { NavLink, Outlet, useLocation } from "react-router";
import { MODULES } from "./modules";

const NAV_GROUPS = [
  { label: "Workspace", paths: ["/", "/research", "/scripts"] },
  { label: "Production", paths: ["/production", "/review"] },
  { label: "Intelligence & system", paths: ["/providers", "/analytics", "/settings"] },
];

const NAV_ICONS: Record<string, string> = {
  "/": "⌂",
  "/research": "⌕",
  "/scripts": "✎",
  "/production": "▤",
  "/review": "◉",
  "/providers": "✳",
  "/analytics": "▥",
  "/settings": "⚙",
};

export function Layout() {
  const location = useLocation();
  const current = MODULES.find(
    (module) => module.path === location.pathname || (module.path !== "/" && location.pathname.startsWith(module.path + "/")),
  );

  return (
    <div className="shell">
      <aside className="sidebar">
        <div className="brand">
          <div className="brand-mark" aria-hidden="true">VI</div>
          <div className="brand-copy">
            <div className="brand-name">GTA VI MEDIA STUDIO</div>
            <div className="brand-caption">Content operations</div>
          </div>
        </div>

        <nav className="nav-groups" aria-label="Studio modules">
          {NAV_GROUPS.map((group) => (
            <div className="nav-group" key={group.label}>
              <p className="nav-group-label">{group.label}</p>
              <ul>
                {group.paths.map((path) => {
                  const module = MODULES.find((item) => item.path === path);
                  if (!module) return null;
                  return (
                    <li key={module.path}>
                      <NavLink to={module.path} end={module.path === "/"}>
                        <span className="nav-icon" aria-hidden="true">{NAV_ICONS[module.path]}</span>
                        <span>{module.label}</span>
                        {module.milestone !== "M0" && module.milestone !== "M2" && (
                          <span className="nav-milestone">{module.milestone}</span>
                        )}
                      </NavLink>
                    </li>
                  );
                })}
              </ul>
            </div>
          ))}
        </nav>

        <div className="sidebar-footer">
          <span className="local-indicator" aria-hidden="true" />
          <div>
            <strong>Local workspace</strong>
            <span>Private instance</span>
          </div>
        </div>
      </aside>

      <div className="main-column">
        <header className="topbar">
          <div className="breadcrumb">GTA VI MEDIA STUDIO <strong>/ {current?.label ?? "Workspace"}</strong></div>
          <div className="topbar-meta">
            <span className="instance-pill"><span className="local-indicator" aria-hidden="true" /> Local instance</span>
          </div>
        </header>
        <main className="content">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
