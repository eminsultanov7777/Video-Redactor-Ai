import type { components, operations } from "./schema";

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
export type AiProvider = components["schemas"]["ProviderOut"];
export type AiKeyStatus = components["schemas"]["KeyStatusOut"];
export type AiModel = components["schemas"]["ModelOut"];
export type AiDefaultModel = components["schemas"]["DefaultModelOut"];
export type AiProviderTest = components["schemas"]["ProviderTestOut"];
export type AiCredentialReport = components["schemas"]["CredentialReportOut"];
export type AiProviderCredentials = components["schemas"]["ProviderCredentialsOut"];
export type AiCredentialOwnership = components["schemas"]["CredentialOwnershipOut"];
export type AiUsage = components["schemas"]["UsageOut"];
export type AiUsageList = components["schemas"]["UsageListOut"];
export type AiUsageSummary = components["schemas"]["UsageSummaryOut"];
export type AiUsageGroup = components["schemas"]["UsageGroupOut"];
export type Project = components["schemas"]["ProjectOut"];
export type ProjectDetail = components["schemas"]["ProjectDetailOut"];
export type ProjectList = components["schemas"]["ProjectListOut"];
export type ProjectStatus = Project["status"];
export type ProjectCreateInput = components["schemas"]["ProjectCreateIn"];
export type ProjectUpdateInput = components["schemas"]["ProjectUpdateIn"];
export type ProjectVersionInput = components["schemas"]["ProjectVersionIn"];
export type AiUsageQuery = NonNullable<operations["list_usage_api_v1_ai_usage_get"]["parameters"]["query"]>;
export type AiUsageOutcome = NonNullable<AiUsageQuery["outcome"]>;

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

/** PUT JSON with the studio token. */
export function apiPut<T>(path: string, body: unknown): Promise<T> {
  return request<T>(path, { method: "PUT", body: JSON.stringify(body) }, true);
}

/** PATCH JSON with the studio token. */
export function apiPatch<T>(path: string, body: unknown): Promise<T> {
  return request<T>(path, { method: "PATCH", body: JSON.stringify(body) }, true);
}

/** DELETE with the studio token; sends an empty JSON body because every write must be application/json. */
export function apiDelete<T>(path: string): Promise<T> {
  return request<T>(path, { method: "DELETE", body: "{}" }, true);
}
