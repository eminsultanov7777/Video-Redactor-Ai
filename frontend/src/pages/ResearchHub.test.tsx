import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { resetSession } from "../api/client";
import { AppRoutes } from "../app/App";
import type { Source } from "../api/research";

const projectId = "2e4e2243-b8cf-5ec7-b2cc-13e6cf167b66";
const sourceId = "fd6aebfa-71dc-58ad-81f4-22d843294b39";
const snapshotId = "6e9185fd-9dfc-5cdc-8aa7-d4edbf0bf395";
const project = {
  id: projectId, name: "Vice City research", status: "active" as const, origin: "user" as const,
  default_format: "long_form" as const, default_language: "en-US", version: 2,
  created_at: "2026-11-20T10:00:00Z", updated_at: "2026-11-21T10:00:00Z", archived_at: null,
  job_count: 0, ai_usage_count: 0,
};
const snapshot = {
  id: snapshotId, source_id: sourceId, version: 1, captured_at: "2026-11-21T10:00:00Z",
  capture_method: "manual_text" as const, content_type: "text/plain", size_bytes: 17,
  sha256: "a".repeat(64), original_filename: null, retrieved_at: null, capture_note: null, is_latest: true,
};
const source: Source = {
  id: sourceId, project_id: projectId, kind: "text", title: "Newswire notes", url: null,
  source_category: "official", rights_status: "public_reference", terms_note: null,
  publisher: "Rockstar Games", author: null, published_on: null, origin_policy: "manual",
  status: "active", version: 1, created_at: "2026-11-21T10:00:00Z", updated_at: "2026-11-21T10:00:00Z", archived_at: null,
};
const packageId = "b1a9cd58-d2f7-56bd-824e-4213e5fb9d14";
const packageVersionId = "bcbb4e17-9272-5559-b81b-1df9a81f3c31";
const contentHash = "b".repeat(64);
const json = (value: unknown, status = 200) => new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json" } });

function setup(options: { sources?: Source[]; sourceError?: boolean; criticalPackage?: boolean } = {}) {
  const requests: Array<{ path: string; method: string; body?: unknown }> = [];
  let admitted: Source[] = options.sources ?? [];
  let packageCount = options.criticalPackage ? 1 : 0;
  let packageVersionSummary: Record<string, unknown> | null = options.criticalPackage ? {
    id: packageVersionId, package_id: packageId, version: 1, topic: "Unverified claim", content_sha256: contentHash,
    claim_count: 1, unresolved_critical_count: 1, created_at: "2026-11-21T10:00:00Z",
    review: { state: "draft", is_latest: true, decided_at: null, stale_reasons: [] },
  } : null;
  let packageVersion: Record<string, unknown> | null = options.criticalPackage ? {
    ...packageVersionSummary, summary: null, claims: [{ id: "51d522ef-6d83-59c7-af8f-f58e3c495b78", ordinal: 1,
      statement: "The source proves a major feature", criticality: "critical", disposition: "unresolved", evidence: [] }], approvals: [],
  } : null;
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const path = String(input);
    const method = init?.method ?? "GET";
    const body = typeof init?.body === "string" ? JSON.parse(init.body) as unknown : undefined;
    requests.push({ path, method, body });
    if (path === "/api/v1/session") return json({ token: "test-session" });
    if (path === `/api/v1/projects/${projectId}`) return json(project);
    if (path.startsWith(`/api/v1/projects/${projectId}/sources?`)) return options.sourceError ? json({ detail: "offline" }, 503) : json({ sources: admitted, next_cursor: null });
    if (path === `/api/v1/projects/${projectId}/sources` && method === "POST") {
      const post = body as { title: string; kind: Source["kind"]; source_category: Source["source_category"]; rights_status: Source["rights_status"] };
      const created = { ...source, title: post.title, kind: post.kind, source_category: post.source_category, rights_status: post.rights_status };
      admitted = [created];
      return json({ source: { ...created, snapshot_count: 1, latest_snapshot: snapshot }, snapshot }, 201);
    }
    if (path === `/api/v1/sources/${sourceId}`) return json({ ...source, snapshot_count: 1, latest_snapshot: snapshot });
    if (path === `/api/v1/sources/${sourceId}/snapshots?limit=100`) return json({ snapshots: [snapshot], next_after_version: null });
    if (path === `/api/v1/snapshots/${snapshotId}/integrity`) return json({ snapshot_id: snapshotId, status: "verified", recorded_sha256: snapshot.sha256, computed_sha256: snapshot.sha256, recorded_size_bytes: 17, computed_size_bytes: 17 });
    if (path === `/api/v1/snapshots/${snapshotId}/content`) return json({ snapshot, encoding: "utf-8", content: "Official source text" });
    if (path === `/api/v1/projects/${projectId}/research-packages?limit=100` && method === "GET") return json({ packages: packageCount ? [{ id: packageId, project_id: projectId, title: "Trailer 2 research", created_at: "2026-11-21T10:00:00Z", version_count: packageVersion ? 1 : 0, latest_version_id: packageVersion ? packageVersionId : null }] : [], next_cursor: null });
    if (path === `/api/v1/projects/${projectId}/research-packages` && method === "POST") { packageCount = 1; return json({ id: packageId, project_id: projectId, title: (body as { title: string }).title, created_at: "2026-11-21T10:00:00Z", version_count: 0, latest_version_id: null }, 201); }
    if (path === `/api/v1/research-packages/${packageId}`) return json({ id: packageId, project_id: projectId, title: "Trailer 2 research", created_at: "2026-11-21T10:00:00Z", version_count: packageVersion ? 1 : 0, latest_version_id: packageVersion ? packageVersionId : null, latest_version: packageVersionSummary });
    if (path === `/api/v1/research-packages/${packageId}/versions?limit=100`) return json({ versions: packageVersionSummary ? [packageVersionSummary] : [], next_cursor: null });
    if (path === `/api/v1/research-packages/${packageId}/versions` && method === "POST") {
      const input = body as { topic: string; summary: string | null };
      packageVersionSummary = { id: packageVersionId, package_id: packageId, version: 1, topic: input.topic, content_sha256: contentHash, claim_count: 0, unresolved_critical_count: 0, created_at: "2026-11-21T10:00:00Z", review: { state: "draft", is_latest: true, decided_at: null, stale_reasons: [] } };
      packageVersion = { ...packageVersionSummary, summary: input.summary, claims: [], approvals: [] };
      return json(packageVersion, 201);
    }
    if (path === `/api/v1/research-package-versions/${packageVersionId}`) return json(packageVersion);
    if (path === `/api/v1/research-package-versions/${packageVersionId}/approve` && method === "POST") { const v = packageVersion as Record<string, unknown>; const review = { state: "approved", is_latest: true, decided_at: "2026-11-21T11:00:00Z", stale_reasons: [] }; packageVersion = { ...v, review, approvals: [{ id: "3ebcd17e-805e-5360-bc33-8a26734f7fca", decision: "approved", target_sha256: contentHash, reviewer: "local_user", note: null, decided_at: "2026-11-21T11:00:00Z" }] }; packageVersionSummary = { ...(packageVersionSummary ?? {}), review }; return json(packageVersion); }
    if (path === `/api/v1/projects/${projectId}/content-plans?limit=100`) return json({ plans: [], next_cursor: null });
    return json({ detail: "not found" }, 404);
  }));
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const view = render(<QueryClientProvider client={queryClient}><MemoryRouter initialEntries={[`/research/projects/${projectId}`]}><AppRoutes /></MemoryRouter></QueryClientProvider>);
  return { requests, view };
}

describe("Research Hub", () => {
  beforeEach(() => resetSession());
  afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

  it("admits a manual text source using the published source contract", async () => {
    const { requests } = setup();
    await screen.findByRole("heading", { name: "Vice City research" });
    fireEvent.change(screen.getByLabelText("Capture type"), { target: { value: "text" } });
    fireEvent.change(screen.getByLabelText("Source title"), { target: { value: "Official notes" } });
    fireEvent.change(screen.getByLabelText("Source text"), { target: { value: "Saved text from Rockstar" } });
    fireEvent.change(screen.getByLabelText("Source category"), { target: { value: "official" } });
    fireEvent.change(screen.getByLabelText("Rights status"), { target: { value: "public_reference" } });
    fireEvent.click(screen.getByRole("button", { name: "Admit source and save snapshot" }));
    expect(await screen.findByRole("button", { name: /Official notes/ })).toBeTruthy();
    const posted = requests.find((request) => request.method === "POST" && request.path === `/api/v1/projects/${projectId}/sources`);
    expect(posted?.body).toMatchObject({
      kind: "text", title: "Official notes", url: null, source_category: "official", rights_status: "public_reference",
      snapshot: { content_type: "text/plain", text: "Saved text from Rockstar", content_base64: null },
    });
    expect((posted?.body as { idempotency_key: string }).idempotency_key).toMatch(/^[a-f0-9-]{36}$/);
    expect(requests.some((request) => request.path.includes("/sources?") && request.method === "GET")).toBe(true);
  });

  it("shows provenance, verified hash and captured content as inert text", async () => {
    setup({ sources: [source] });
    await screen.findByRole("button", { name: /Newswire notes/ });
    fireEvent.click(screen.getByRole("button", { name: /Newswire notes/ }));
    expect(await screen.findByText(/Publisher: Rockstar Games/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Verify hash" }));
    expect(await screen.findByText("Hash verified")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "View captured content" }));
    expect(await screen.findByText("Official source text")).toBeTruthy();
    expect(screen.getByLabelText("Captured source content").tagName).toBe("PRE");
  });

  it("shows an explicit offline state and retry for source loading", async () => {
    const { requests } = setup({ sourceError: true });
    expect(await screen.findByText("Sources could not be loaded.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(requests.filter((request) => request.path.includes("/sources?")).length).toBeGreaterThan(1));
  });

  it("creates an immutable research package version and approves its exact hash", async () => {
    const { requests } = setup();
    await screen.findByRole("heading", { name: "Vice City research" });
    fireEvent.click(screen.getByRole("button", { name: "Research packages" }));
    fireEvent.change(screen.getByLabelText("New package"), { target: { value: "Trailer 2 research" } });
    fireEvent.click(screen.getByRole("button", { name: "Create" }));
    await screen.findByRole("heading", { name: "Create a new package version" });
    fireEvent.change(screen.getByLabelText("Topic"), { target: { value: "What the trailer shows" } });
    fireEvent.change(screen.getByLabelText("Summary"), { target: { value: "Manual evidence review" } });
    fireEvent.click(screen.getByRole("button", { name: "Save new version" }));
    expect(await screen.findByRole("button", { name: "Approve this exact version" })).toBeTruthy();
    const versionRequest = requests.find((request) => request.method === "POST" && request.path === `/api/v1/research-packages/${packageId}/versions`);
    expect(versionRequest?.body).toEqual({ topic: "What the trailer shows", summary: "Manual evidence review", claims: [] });
    fireEvent.click(screen.getByRole("button", { name: "Approve this exact version" }));
    await waitFor(() => expect(requests.some((request) => request.method === "POST" && request.path === `/api/v1/research-package-versions/${packageVersionId}/approve`)).toBe(true));
    expect(requests.find((request) => request.path.endsWith("/approve"))?.body).toEqual({ expected_sha256: contentHash, note: null });
  });

  it("blocks approval while critical claims remain unresolved", async () => {
    setup({ criticalPackage: true });
    await screen.findByRole("heading", { name: "Vice City research" });
    fireEvent.click(screen.getByRole("button", { name: "Research packages" }));
    fireEvent.click(await screen.findByRole("button", { name: /Trailer 2 research/ }));
    expect(await screen.findByText(/Unresolved critical claim/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Approve this exact version" })).toHaveProperty("disabled", true);
  });
});
