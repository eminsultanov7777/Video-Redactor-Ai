import type { components } from "./schema";

export type Health = components["schemas"]["HealthOut"];
export type Worker = components["schemas"]["WorkerOut"];
export type Diagnostics = components["schemas"]["DiagnosticsOut"];
export type Job = components["schemas"]["JobOut"];
export type JobDetail = components["schemas"]["JobDetailOut"];
export type JobStatus = Job["status"];
export type LogPage = components["schemas"]["LogPageOut"];
export type LogLine = components["schemas"]["LogLineOut"];
export type Dashboard = components["schemas"]["DashboardOut"];
export type JobType = components["schemas"]["JobTypeOut"];

export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

const TOKEN_HEADER = "X-Studio-Token";
let tokenPromise: Promise<string> | null = null;

/** Fetch the per-install token once; the backend only answers same-origin fetches. */
function sessionToken(): Promise<string> {
  tokenPromise ??= fetch("/api/v1/session", { credentials: "omit", cache: "no-store" }).then(async (response) => {
    if (!response.ok) {
      tokenPromise = null;
      throw new ApiError(response.status, "could not start a studio session");
    }
    const body = (await response.json()) as { token: string };
    return body.token;
  });
  return tokenPromise;
}

export function resetSession(): void {
  tokenPromise = null;
}

async function errorMessage(response: Response, path: string): Promise<string> {
  try {
    const body = (await response.json()) as { detail?: unknown };
    if (typeof body.detail === "string") return body.detail;
  } catch {
    // not JSON
  }
  return `${path} failed with ${response.status}`;
}

async function request<T>(path: string, init: RequestInit, retry: boolean): Promise<T> {
  const token = await sessionToken();
  const headers: Record<string, string> = { [TOKEN_HEADER]: token };
  if (init.body !== undefined) headers["Content-Type"] = "application/json";
  const response = await fetch(path, { ...init, headers, credentials: "omit" });
  if (response.status === 401 && retry) {
    resetSession();
    return request<T>(path, init, false);
  }
  if (!response.ok) {
    throw new ApiError(response.status, await errorMessage(response, path));
  }
  return (await response.json()) as T;
}

/** GET a JSON endpoint with the studio token; refreshes the token once on 401. */
export function apiGet<T>(path: string, retry = true): Promise<T> {
  return request<T>(path, { method: "GET" }, retry);
}

/** POST JSON with the studio token (write requests must be application/json). */
export function apiPost<T>(path: string, body: unknown = {}): Promise<T> {
  return request<T>(path, { method: "POST", body: JSON.stringify(body) }, true);
}
