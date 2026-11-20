import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { apiGet, ApiError, resetSession } from "./client";

const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

describe("apiGet", () => {
  const fetchMock = vi.fn();

  beforeEach(() => {
    resetSession();
    fetchMock.mockReset();
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("fetches the session token once and sends it on every request", async () => {
    fetchMock.mockImplementation((url: string) =>
      Promise.resolve(url === "/api/v1/session" ? json(200, { token: "t1" }) : json(200, { ok: true })),
    );
    await apiGet("/api/v1/health");
    await apiGet("/api/v1/worker");
    const sessionCalls = fetchMock.mock.calls.filter(([url]) => url === "/api/v1/session");
    expect(sessionCalls).toHaveLength(1);
    for (const [url, init] of fetchMock.mock.calls) {
      if (url !== "/api/v1/session") {
        expect(init.headers["X-Studio-Token"]).toBe("t1");
        expect(init.credentials).toBe("omit");
      }
    }
  });

  it("refreshes the token once after a 401", async () => {
    let tokens = 0;
    fetchMock.mockImplementation((url: string, init?: { headers: Record<string, string> }) => {
      if (url === "/api/v1/session") return Promise.resolve(json(200, { token: `t${++tokens}` }));
      return Promise.resolve(init?.headers["X-Studio-Token"] === "t2" ? json(200, { ok: 1 }) : json(401, {}));
    });
    await expect(apiGet("/api/v1/health")).resolves.toEqual({ ok: 1 });
    expect(tokens).toBe(2);
  });

  it("raises ApiError with the status on failure", async () => {
    fetchMock.mockImplementation((url: string) =>
      Promise.resolve(url === "/api/v1/session" ? json(200, { token: "t" }) : json(500, {})),
    );
    await expect(apiGet("/api/v1/health")).rejects.toMatchObject({ status: 500 });
    await expect(apiGet("/api/v1/health")).rejects.toBeInstanceOf(ApiError);
  });

  it("does not cache a failed session bootstrap", async () => {
    fetchMock.mockResolvedValueOnce(json(403, {}));
    await expect(apiGet("/api/v1/health")).rejects.toMatchObject({ status: 403 });
    fetchMock.mockImplementation((url: string) =>
      Promise.resolve(url === "/api/v1/session" ? json(200, { token: "t" }) : json(200, { ok: 2 })),
    );
    await expect(apiGet("/api/v1/health")).resolves.toEqual({ ok: 2 });
  });
});
