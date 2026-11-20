import { NavLink, Outlet } from "react-router";
import { MODULES } from "./modules";

export function Layout() {
  return (
    <div className="shell">
      <nav className="sidebar" aria-label="Studio modules">
        <div className="brand">GTA VI Media Studio</div>
        <ul>
          {MODULES.map((module) => (
            <li key={module.path}>
              <NavLink to={module.path} end={module.path === "/"}>
                {module.label}
              </NavLink>
            </li>
          ))}
        </ul>
      </nav>
      <main className="content">
        <Outlet />
      </main>
    </div>
  );
}
