import { vi } from "vitest";

/** Return from a handler to answer with a non-200 status. */
export class Reply {
  constructor(
    readonly status: number,
    readonly body: unknown,
  ) {}
}

type Handler = (url: URL, init: RequestInit | undefined) => unknown;

export interface FakeApi {
  calls: { method: string; path: string; body: unknown; headers: Record<string, string> }[];
  route: (method: string, path: string | RegExp, handler: Handler) => void;
}

/** Stubs fetch with a tiny router; the session token endpoint is always available. */
export function installFakeApi(): FakeApi {
  const routes: { method: string; path: string | RegExp; handler: Handler }[] = [];
  const api: FakeApi = {
    calls: [],
    route: (method, path, handler) => routes.unshift({ method, path, handler }),
  };
  api.route("GET", "/api/v1/session", () => ({ token: "t" }));
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string, init?: RequestInit) => {
      const url = new URL(input, "http://127.0.0.1:5173");
      const method = init?.method ?? "GET";
      const headers = (init?.headers ?? {}) as Record<string, string>;
      api.calls.push({
        method,
        path: url.pathname + url.search,
        body: typeof init?.body === "string" ? JSON.parse(init.body) : undefined,
        headers,
      });
      const match = routes.find(
        (r) =>
          r.method === method && (typeof r.path === "string" ? r.path === url.pathname : r.path.test(url.pathname)),
      );
      if (!match) return new Response(JSON.stringify({ detail: "not found" }), { status: 404 });
      const result = match.handler(url, init);
      if (result instanceof Reply) return new Response(JSON.stringify(result.body), { status: result.status });
      return new Response(JSON.stringify(result), { status: 200 });
    }),
  );
  return api;
}

export function job(overrides: Record<string, unknown> = {}) {
  return {
    id: "job_1",
    type: "demo.steps",
    status: "running",
    progress: 0.5,
    progress_note: "1 of 2 steps done",
    attempts: 1,
    max_attempts: 3,
    retry_policy: "resume",
    cancel_requested: false,
    error: null,
    payload: {},
    result: null,
    retry_of: null,
    project_id: null,
    created_at: "2026-11-20T12:00:00Z",
    started_at: "2026-11-20T12:00:01Z",
    finished_at: null,
    ...overrides,
  };
}
