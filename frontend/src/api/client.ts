import type { components } from "./schema";

export type Health = components["schemas"]["HealthOut"];
export type Worker = components["schemas"]["WorkerOut"];
export type Diagnostics = components["schemas"]["DiagnosticsOut"];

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

/** GET a JSON endpoint with the studio token; refreshes the token once on 401. */
export async function apiGet<T>(path: string, retry = true): Promise<T> {
  const token = await sessionToken();
  const response = await fetch(path, { headers: { [TOKEN_HEADER]: token }, credentials: "omit" });
  if (response.status === 401 && retry) {
    resetSession();
    return apiGet<T>(path, false);
  }
  if (!response.ok) {
    throw new ApiError(response.status, `${path} failed with ${response.status}`);
  }
  return (await response.json()) as T;
}
