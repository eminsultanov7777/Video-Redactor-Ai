import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { resetSession } from "../api/client";
import { AppRoutes } from "../app/App";
import { installFakeApi, job, type FakeApi } from "../test/fakeApi";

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

let api: FakeApi;

beforeEach(() => {
  resetSession();
  api = installFakeApi();
  api.route("GET", "/api/v1/health", () => ({ status: "ok", version: "0.1.0" }));
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("dashboard", () => {
  it("shows job counters, the worker and recent jobs linking to their detail page", async () => {
    api.route("GET", "/api/v1/dashboard", () => ({
      counts: { running: 1, queued: 2, needs_verification: 1, failed_recent: 3 },
      recent_jobs: [job({ id: "job_9", type: "system.backup", status: "failed" })],
      worker: { online: true, last_seen_at: "2026-11-20T12:00:00Z" },
    }));
    renderAt("/");
    const counters = await screen.findByLabelText("Job counters");
    await waitFor(() => expect(counters.textContent).toContain("Failed · 24 hours3jobs"));
    expect(counters.textContent).toContain("In queue2jobs");
    expect(counters.textContent).toContain("Needs verification1job");
    expect(await screen.findByText("Worker online")).toBeTruthy();
    const link = await screen.findByRole("link", { name: "system.backup" });
    expect(link.getAttribute("href")).toBe("/jobs/job_9");
    expect(screen.getByText("Failed")).toBeTruthy();
  });
});

describe("job detail", () => {
  it("shows steps and progress, polls new log lines with the cursor, and cancels", async () => {
    let state = job({ steps: [{ name: "step-1", status: "succeeded", output_path: "projects/_jobs/job_1/steps/step-1.txt", size_bytes: 3, started_at: "2026-11-20T12:00:01Z", finished_at: "2026-11-20T12:00:02Z" }] });
    api.route("GET", "/api/v1/jobs/job_1", () => state);
    api.route("GET", "/api/v1/jobs/job_1/logs", (url) => {
      const after = Number(url.searchParams.get("after"));
      if (after === 0) return { logs: [{ id: 1, ts: "2026-11-20T12:00:00Z", level: "info", message: "queued demo.steps" }], next_after: 1 };
      if (after === 1) return { logs: [{ id: 2, ts: "2026-11-20T12:00:03Z", level: "info", message: "step step-2 started" }], next_after: 2 };
      return { logs: [], next_after: after };
    });
    api.route("POST", "/api/v1/jobs/job_1/cancel", () => {
      state = { ...state, cancel_requested: true };
      return state;
    });

    renderAt("/jobs/job_1");
    expect(await screen.findByText("Running")).toBeTruthy();
    expect(screen.getByText(/1 of 2 steps done/)).toBeTruthy();
    expect(screen.getByText(/step-1\.txt/)).toBeTruthy();
    expect(await screen.findByText("queued demo.steps")).toBeTruthy();
    expect(await screen.findByText("step step-2 started", {}, { timeout: 5000 })).toBeTruthy();
    const logCalls = api.calls.filter((c) => c.path.startsWith("/api/v1/jobs/job_1/logs"));
    expect(logCalls[0].path).toBe("/api/v1/jobs/job_1/logs?after=0");
    expect(logCalls[1].path).toBe("/api/v1/jobs/job_1/logs?after=1");

    fireEvent.click(screen.getByRole("button", { name: "Cancel job" }));
    await waitFor(() => expect(api.calls.some((c) => c.method === "POST" && c.path === "/api/v1/jobs/job_1/cancel")).toBe(true));
    const post = api.calls.find((c) => c.method === "POST")!;
    expect(post.headers["Content-Type"]).toBe("application/json");
    expect(post.headers["X-Studio-Token"]).toBe("t");
    await waitFor(() => expect(screen.queryByRole("button", { name: "Cancel job" })).toBeNull());
  });

  it("offers a retry for a failed job and explains needs_verification", async () => {
    api.route("GET", "/api/v1/jobs/job_f", () =>
      job({
        id: "job_f",
        status: "failed",
        error: "RuntimeError: boom",
        steps: [{ name: "step-2", status: "running", output_path: null, size_bytes: null, started_at: "2026-11-20T12:00:01Z", finished_at: null }],
      }),
    );
    api.route("GET", "/api/v1/jobs/job_v", () => job({ id: "job_v", status: "needs_verification", steps: [] }));
    api.route("GET", /\/logs$/, () => ({ logs: [], next_after: 0 }));
    renderAt("/jobs/job_f");
    expect(await screen.findByText("RuntimeError: boom")).toBeTruthy();
    expect(screen.getByText("stopped before it finished")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Retry as a new job" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Cancel job" })).toBeNull();
    cleanup();
    renderAt("/jobs/job_v");
    expect(await screen.findByText(/never retried automatically/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Retry as a new job" })).toBeNull();
  });
});

describe("settings", () => {
  it("starts a backup job and links to it", async () => {
    api.route("GET", "/api/v1/diagnostics", () => ({
      version: "0.1.0",
      database: { path: "x", revision: "0002", head: "0002", ok: true, error: null },
      disk: { data_root: "C:\\data", free_bytes: 1e10, root_access_warnings: [], access_warnings: {} },
      tools: { ffmpeg: null, ffprobe: null },
      worker: { online: true, worker_id: "w", pid: 1, last_seen_at: null },
    }));
    api.route("POST", "/api/v1/jobs", () => job({ id: "job_b", type: "system.backup", status: "queued" }));
    renderAt("/settings");
    fireEvent.click(await screen.findByRole("button", { name: "Back up database now" }));
    const link = await screen.findByRole("link", { name: "view progress" });
    expect(link.getAttribute("href")).toBe("/jobs/job_b");
    expect(api.calls.find((c) => c.method === "POST")?.body).toEqual({ type: "system.backup" });
    expect(screen.getByText(/private \(only your account/)).toBeTruthy();
  });

  it("shows root ACL and sensitive subfolder warnings separately", async () => {
    api.route("GET", "/api/v1/diagnostics", () => ({
      version: "0.1.0",
      database: { path: "x", revision: "0002", head: "0002", ok: true, error: null },
      disk: {
        data_root: "C:\\data",
        free_bytes: 1e10,
        root_access_warnings: ["Event Log Readers (S-1-5-32-573)"],
        access_warnings: { db: ["Users"] },
      },
      tools: { ffmpeg: null, ffprobe: null },
      worker: { online: false, worker_id: null, pid: null, last_seen_at: null },
    }));
    renderAt("/settings");
    expect(await screen.findByText("Data root access")).toBeTruthy();
    expect(screen.getByText(/Event Log Readers \(S-1-5-32-573\)/)).toBeTruthy();
    expect(screen.getByText("Sensitive subfolder access")).toBeTruthy();
    expect(screen.getByText(/db \(Users\)/)).toBeTruthy();
  });
});
