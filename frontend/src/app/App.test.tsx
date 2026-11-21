import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { resetSession } from "../api/client";
import { AppRoutes } from "./App";
import { MODULES } from "./modules";

const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200 });

function renderAt(path: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <AppRoutes />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("studio shell", () => {
  beforeEach(() => {
    resetSession();
    vi.stubGlobal(
      "fetch",
      vi.fn((url: string) => {
        if (url === "/api/v1/session") return Promise.resolve(json({ token: "t" }));
        if (url === "/api/v1/health") return Promise.resolve(json({ status: "ok", version: "0.1.0" }));
        if (url === "/api/v1/dashboard")
          return Promise.resolve(
            json({
              counts: { running: 0, queued: 0, needs_verification: 0, failed_recent: 0 },
              recent_jobs: [],
              worker: { online: true, last_seen_at: "2026-11-20T12:00:00Z" },
            }),
          );
        return Promise.reject(new Error(`unexpected ${url}`));
      }),
    );
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("shows all eight modules in the navigation", () => {
    renderAt("/");
    const nav = screen.getByRole("navigation", { name: "Studio modules" });
    expect(MODULES).toHaveLength(8);
    for (const module of MODULES) {
      expect(nav.textContent).toContain(module.label);
    }
  });

  it("shows API and worker status on the dashboard", async () => {
    renderAt("/");
    expect(await screen.findByText("API ok · v0.1.0")).toBeTruthy();
    expect(await screen.findByText("Worker online")).toBeTruthy();
  });

  it("describes the implemented Research Hub without claiming it is still upcoming", () => {
    renderAt("/");
    expect(screen.getByText(/Project research, source admission and human-reviewed content plans are available/)).toBeTruthy();
    expect(screen.getByText(/Script production is planned for M3\.1/)).toBeTruthy();
    expect(screen.queryByText(/Research workspace is the next feature being built/)).toBeNull();
  });

  it("marks modules that are not built yet with their milestone", () => {
    renderAt("/production");
    expect(screen.getByRole("heading", { name: "Production Studio" })).toBeTruthy();
    expect(screen.getByText(/milestone M4/)).toBeTruthy();
  });
});
