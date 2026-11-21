import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { resetSession } from "../../api/client";
import { AppRoutes } from "../../app/App";
import { installFakeApi, Reply, type FakeApi } from "../../test/fakeApi";

const PROJECT = "11111111-1111-4111-8111-111111111111";
const SOURCE = "22222222-2222-4222-8222-222222222222";
const SNAPSHOT = "33333333-3333-4333-8333-333333333333";
const SHA = "a".repeat(64);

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

const project = {
  id: PROJECT,
  name: "Vice City research",
  status: "active",
  origin: "user",
  default_format: null,
  default_language: null,
  version: 1,
  created_at: "2026-11-22T10:00:00Z",
  updated_at: "2026-11-22T10:00:00Z",
  archived_at: null,
};

const snapshot = {
  id: SNAPSHOT,
  source_id: SOURCE,
  version: 1,
  captured_at: "2026-11-22T10:05:00Z",
  capture_method: "manual",
  content_type: "text/html",
  size_bytes: 42,
  sha256: SHA,
  retrieved_at: null,
  capture_note: null,
};

const source = {
  id: SOURCE,
  project_id: PROJECT,
  title: "Newswire: trailer 2",
  url: "https://www.rockstargames.com/newswire/article/example",
  source_category: "official",
  publisher: null,
  author: null,
  published_on: null,
  status: "active",
  version: 1,
  created_at: "2026-11-22T10:05:00Z",
  updated_at: "2026-11-22T10:05:00Z",
  archived_at: null,
};

describe("Research Hub (M3.0-B)", () => {
  let api: FakeApi;

  beforeEach(() => {
    resetSession();
    api = installFakeApi();
    api.route("GET", "/api/v1/projects", () => ({ projects: [project], next_cursor: null }));
    api.route("GET", `/api/v1/projects/${PROJECT}`, () => project);
    api.route("GET", `/api/v1/projects/${PROJECT}/sources`, () => ({ sources: [source], next_cursor: null }));
    api.route("GET", `/api/v1/sources/${SOURCE}`, () => ({ ...source, snapshot_count: 1, latest_snapshot: snapshot }));
    api.route("GET", `/api/v1/sources/${SOURCE}/snapshots`, () => ({ snapshots: [snapshot], next_after_version: null }));
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("lists projects and creates one", async () => {
    api.route("POST", "/api/v1/projects", () => new Reply(201, { ...project, name: "New" }));
    renderAt("/research");
    const link = await screen.findByRole("link", { name: "Vice City research" });
    expect(link.getAttribute("href")).toBe(`/research/projects/${PROJECT}`);
    fireEvent.change(screen.getByLabelText(/New project name/), { target: { value: "New" } });
    fireEvent.click(screen.getByRole("button", { name: "Create project" }));
    await waitFor(() => expect(api.calls.some((call) => call.method === "POST" && call.path === "/api/v1/projects")).toBe(true));
    expect(api.calls.find((call) => call.method === "POST")?.body).toEqual({ name: "New" });
  });

  it("lists sources and admits one with nulls for unknown metadata and no client-side hash", async () => {
    api.route("POST", `/api/v1/projects/${PROJECT}/sources`, () => new Reply(201, { source, snapshot }));
    renderAt(`/research/projects/${PROJECT}`);
    const table = await screen.findByRole("table", { name: "Sources" });
    const link = within(table).getByRole("link", { name: "Newswire: trailer 2" });
    expect(link.getAttribute("href")).toBe(`/research/sources/${SOURCE}`);
    const form = screen.getByRole("form", { name: "Admit source" });
    fireEvent.change(within(form).getByLabelText(/^Title/), { target: { value: "Official post" } });
    fireEvent.change(within(form).getByLabelText(/^Captured content/), { target: { value: "  exact text \n" } });
    fireEvent.click(within(form).getByRole("button", { name: "Admit source" }));
    await screen.findByText(/Source admitted with snapshot version 1/);
    const post = api.calls.find((call) => call.method === "POST" && call.path.endsWith("/sources"));
    expect(post?.body).toEqual({
      title: "Official post",
      source_category: "official",
      url: null,
      publisher: null,
      author: null,
      published_on: null,
      snapshot: { content: "  exact text \n", content_type: "text/plain" },
    });
  });

  it("shows a validation error from the server", async () => {
    api.route("POST", `/api/v1/projects/${PROJECT}/sources`, () => new Reply(422, { detail: "url must be an absolute http or https URL" }));
    renderAt(`/research/projects/${PROJECT}`);
    const form = await screen.findByRole("form", { name: "Admit source" });
    fireEvent.change(within(form).getByLabelText(/^Title/), { target: { value: "t" } });
    fireEvent.change(within(form).getByLabelText(/^Captured content/), { target: { value: "x" } });
    fireEvent.click(within(form).getByRole("button", { name: "Admit source" }));
    expect(await screen.findByText("url must be an absolute http or https URL")).toBeTruthy();
  });

  it("shows snapshot history, integrity and content as plain text only", async () => {
    const html = "<script>window.__pwned = true</script><b>bold</b>";
    api.route("GET", `/api/v1/snapshots/${SNAPSHOT}/integrity`, () => ({
      snapshot_id: SNAPSHOT,
      status: "verified",
      recorded_sha256: SHA,
      computed_sha256: SHA,
      recorded_size_bytes: 42,
      computed_size_bytes: 42,
    }));
    api.route("GET", `/api/v1/snapshots/${SNAPSHOT}/content`, () => ({ snapshot, content: html }));
    renderAt(`/research/sources/${SOURCE}`);
    expect(await screen.findByRole("heading", { name: "Newswire: trailer 2" })).toBeTruthy();
    expect(screen.getByText(SHA)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Inspect v1" }));
    expect(await screen.findByText(/Verified: the stored bytes match/)).toBeTruthy();
    const pre = await screen.findByText(html);
    expect(pre.tagName).toBe("PRE");
    expect(pre.querySelector("script, b")).toBeNull();
    expect((window as unknown as { __pwned?: boolean }).__pwned).toBeUndefined();
  });

  it("reports an integrity mismatch and refused content", async () => {
    api.route("GET", `/api/v1/snapshots/${SNAPSHOT}/integrity`, () => ({
      snapshot_id: SNAPSHOT,
      status: "mismatch",
      recorded_sha256: SHA,
      computed_sha256: "b".repeat(64),
      recorded_size_bytes: 42,
      computed_size_bytes: 42,
    }));
    api.route("GET", `/api/v1/snapshots/${SNAPSHOT}/content`, () => new Reply(409, { detail: "snapshot integrity check failed; the content is not served" }));
    renderAt(`/research/sources/${SOURCE}`);
    fireEvent.click(await screen.findByRole("button", { name: "Inspect v1" }));
    expect(await screen.findByText(/Integrity mismatch/)).toBeTruthy();
    expect(await screen.findByText(/integrity check failed/)).toBeTruthy();
  });

  it("captures a new snapshot", async () => {
    api.route("POST", `/api/v1/sources/${SOURCE}/snapshots`, () => new Reply(201, { ...snapshot, version: 2 }));
    renderAt(`/research/sources/${SOURCE}`);
    const form = await screen.findByRole("form", { name: "Capture snapshot" });
    fireEvent.change(within(form).getByLabelText(/^Captured content/), { target: { value: "v2 text" } });
    fireEvent.click(within(form).getByRole("button", { name: "Capture snapshot" }));
    await waitFor(() =>
      expect(api.calls.find((call) => call.method === "POST" && call.path.endsWith("/snapshots"))?.body).toEqual({
        content: "v2 text",
        content_type: "text/plain",
      }),
    );
  });
});
