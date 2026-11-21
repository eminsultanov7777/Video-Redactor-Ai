import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { resetSession } from "../api/client";
import { AppRoutes } from "../app/App";

const publicId = "a7b18fc2-7126-5a52-a603-0d9e490beed4";
const row = {
  id: publicId,
  name: "Vice City vehicles",
  status: "active" as const,
  origin: "user" as const,
  default_format: "short" as const,
  default_language: "en-US",
  version: 5,
  created_at: "2026-11-20T10:00:00Z",
  updated_at: "2026-11-21T10:00:00Z",
  archived_at: null,
};
const detail = { ...row, job_count: 2, ai_usage_count: 3 };
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

function renderAt(path: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}><AppRoutes /></MemoryRouter>
    </QueryClientProvider>,
  );
}

function mockProjectApi(options: { projects?: unknown[]; listError?: boolean } = {}) {
  const requests: Array<{ url: string; method: string; body?: unknown }> = [];
  const projects = options.projects ?? [row];
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    const body = typeof init?.body === "string" ? JSON.parse(init.body) as unknown : undefined;
    requests.push({ url, method, body });
    if (url === "/api/v1/session") return json({ token: "session" });
    if (url.startsWith("/api/v1/projects?") && method === "GET") {
      if (options.listError) return json({ detail: "offline" }, 503);
      return json({ projects, next_cursor: null });
    }
    if (url === `/api/v1/projects/${publicId}` && method === "GET") return json(detail);
    if (url === "/api/v1/projects" && method === "POST") return json({ ...row, ...(body as Record<string, unknown>) });
    if (url === `/api/v1/projects/${publicId}` && method === "PATCH") return json({ ...row, ...(body as Record<string, unknown>), version: 6 });
    if (url === `/api/v1/projects/${publicId}/archive` && method === "POST") return json({ ...row, status: "archived", version: 6 });
    if (url === `/api/v1/projects/${publicId}/unarchive` && method === "POST") return json({ ...row, version: 6 });
    return Promise.reject(new Error(`unexpected ${method} ${url}`));
  }));
  return requests;
}

describe("Projects and project workspace", () => {
  beforeEach(() => resetSession());
  afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

  it("renders real project data and an honest empty state", async () => {
    mockProjectApi({ projects: [] });
    renderAt("/research");
    expect(await screen.findByRole("heading", { name: "No active projects yet" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Create your first project" })).toBeTruthy();
  });

  it("shows an API error and offers a retry without fabricated projects", async () => {
    const requests = mockProjectApi({ listError: true });
    renderAt("/research");
    expect(await screen.findByRole("heading", { name: "Projects are unavailable" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Try again" })).toBeTruthy();
    expect(requests.some((request) => request.url.startsWith("/api/v1/projects?") && new URLSearchParams(request.url.split("?")[1]).get("status") === "active")).toBe(true);
  });

  it("creates a project with the existing API contract and opens its public UUID workspace", async () => {
    const requests = mockProjectApi({ projects: [] });
    renderAt("/research");
    fireEvent.click(await screen.findByRole("button", { name: "Create your first project" }));
    fireEvent.change(screen.getByPlaceholderText("e.g. Vice City vehicle rumors"), { target: { value: "  Vice City vehicles  " } });
    fireEvent.change(screen.getByLabelText("Default format"), { target: { value: "long_form" } });
    fireEvent.change(screen.getByLabelText("Default language"), { target: { value: "en-US" } });
    fireEvent.click(screen.getByRole("button", { name: "Create project" }));

    expect(await screen.findByRole("heading", { name: "Vice City vehicles" })).toBeTruthy();
    const create = requests.find((request) => request.method === "POST" && request.url === "/api/v1/projects");
    expect(create?.body).toEqual({ name: "Vice City vehicles", default_format: "long_form", default_language: "en-US" });
    expect(requests.some((request) => request.url === `/api/v1/projects/${publicId}`)).toBe(true);
    expect(screen.getByRole("heading", { name: "Evidence workspace" })).toBeTruthy();
    expect(screen.getByText(/Manual source capture, immutable evidence and version-bound human review/)).toBeTruthy();
  });

  it("rejects an invalid language tag before sending the create request", async () => {
    const requests = mockProjectApi({ projects: [] });
    renderAt("/research");
    fireEvent.click(await screen.findByRole("button", { name: "Create your first project" }));
    fireEvent.change(screen.getByPlaceholderText("e.g. Vice City vehicle rumors"), { target: { value: "New topic" } });
    fireEvent.change(screen.getByLabelText("Default language"), { target: { value: "English!" } });
    expect(screen.getByText("Use a language tag such as en or en-US.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Create project" })).toHaveProperty("disabled", true);
    expect(requests.some((request) => request.method === "POST" && request.url === "/api/v1/projects")).toBe(false);
  });

  it("sends optimistic version with project edits", async () => {
    const requests = mockProjectApi();
    renderAt(`/research/projects/${publicId}`);
    expect(await screen.findByRole("heading", { name: "Vice City vehicles" })).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Project name"), { target: { value: "Vice City car rumors" } });
    fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(requests.some((request) => request.method === "PATCH")).toBe(true));
    expect(requests.find((request) => request.method === "PATCH")?.body).toEqual({
      expected_version: 5,
      name: "Vice City car rumors",
      default_format: "short",
      default_language: "en-US",
    });
  });

  it("requires an explicit confirmation before archiving and sends the current version", async () => {
    const requests = mockProjectApi();
    renderAt(`/research/projects/${publicId}`);
    await screen.findByRole("heading", { name: "Vice City vehicles" });
    fireEvent.click(screen.getByRole("button", { name: "Archive project" }));
    expect(screen.getByText("Archive this project? Nothing will be deleted.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Confirm archive" }));
    await waitFor(() => expect(requests.some((request) => request.url.endsWith("/archive") && request.method === "POST")).toBe(true));
    expect(requests.find((request) => request.url.endsWith("/archive"))?.body).toEqual({ expected_version: 5 });
  });
});
