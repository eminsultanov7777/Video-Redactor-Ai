import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { resetSession, type AiProvider } from "../../api/client";
import { AppRoutes } from "../../app/App";
import { installFakeApi, job, Reply, type FakeApi } from "../../test/fakeApi";
import { formatCost, formatNanoUnits, formatTokens } from "./format";

const KEY = "test-only-never-paid-key-ui-7c3d";

function renderAt(path: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const view = render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>
        <AppRoutes />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { ...view, client };
}

function provider(overrides: Record<string, unknown> = {}): AiProvider {
  return {
    id: "gemini",
    display_name: "Google Gemini",
    enabled: true,
    key_configured: false,
    key_updated_at: null,
    last_test_status: null,
    last_tested_at: null,
    last_test_error_code: null,
    ...overrides,
  } as AiProvider;
}

function model(overrides: Record<string, unknown> = {}) {
  return {
    id: "gemini-3.8-flash",
    provider_id: "gemini",
    provider_model_id: "gemini-3.8-flash",
    display_name: "Gemini 3.8 Flash",
    registered: true,
    curated: true,
    enabled: true,
    availability: "unknown",
    context_window_tokens: 1048576,
    max_output_tokens: null,
    pricing_tier: null,
    price_configured: false,
    is_default: false,
    ...overrides,
  };
}

function usageRow(overrides: Record<string, unknown> = {}) {
  return {
    id: "00000000-0000-0000-0000-000000000001",
    provider_id: "gemini",
    model_id: null,
    purpose: "provider_test",
    outcome: "succeeded",
    error_category: null,
    requested_at: "2026-11-21T10:00:00Z",
    completed_at: "2026-11-21T10:00:01Z",
    input_tokens: null,
    output_tokens: null,
    cached_input_tokens: null,
    usage_source: "unavailable",
    cost_nano_units: null,
    currency: null,
    cost_source: "unavailable",
    job_id: "job_t1",
    project_id: null,
    ...overrides,
  };
}

let api: FakeApi;
let providers: AiProvider[];

beforeEach(() => {
  resetSession();
  api = installFakeApi();
  providers = [provider(), provider({ id: "openrouter", display_name: "OpenRouter", enabled: false })];
  api.route("GET", "/api/v1/ai/providers", () => providers);
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const card = async (name: string) => (await screen.findByRole("heading", { name: new RegExp(name) })).closest("article")!;
const noKeyAnywhere = () => {
  expect(document.body.innerHTML).not.toContain(KEY);
  expect(window.localStorage.length).toBe(0);
  expect(window.sessionStorage.length).toBe(0);
};

describe("providers", () => {
  it("lists providers with enabled, key and last-test status without claiming health", async () => {
    providers = [
      provider({ key_configured: true, key_updated_at: "2026-11-21T09:00:00Z" }),
      provider({
        id: "openrouter", display_name: "OpenRouter", key_configured: true,
        last_test_status: "failed", last_tested_at: "2026-11-21T09:30:00Z", last_test_error_code: "authentication",
      }),
    ];
    renderAt("/providers");
    const gemini = await card("Google Gemini");
    expect(within(gemini).getByText("Enabled")).toBeTruthy();
    expect(within(gemini).getByText("Key configured")).toBeTruthy();
    expect(within(gemini).getByText("Not tested")).toBeTruthy(); // a key alone is not a passed test
    const openrouter = await card("OpenRouter");
    expect(within(openrouter).getByText(/Last test failed \(key rejected\)/)).toBeTruthy();
    expect(within(openrouter).getByText("openrouter")).toBeTruthy();
  });

  it("enables and disables a provider", async () => {
    api.route("PUT", "/api/v1/ai/providers/openrouter", (_url, init) => {
      const body = JSON.parse(String(init?.body)) as { enabled: boolean };
      providers = [providers[0], { ...providers[1], enabled: body.enabled }];
      return providers[1];
    });
    renderAt("/providers");
    const openrouter = await card("OpenRouter");
    fireEvent.click(within(openrouter).getByRole("button", { name: "Enable provider" }));
    expect(await within(openrouter).findByRole("button", { name: "Disable provider" })).toBeTruthy();
    expect(api.calls.find((c) => c.method === "PUT")?.body).toEqual({ enabled: true });
  });

  it("shows an error state when providers cannot be loaded", async () => {
    api.route("GET", "/api/v1/ai/providers", () => new Reply(500, { detail: "server error" }));
    renderAt("/providers");
    expect(await screen.findByText(/Providers are unavailable/)).toBeTruthy();
  });
});

describe("API keys", () => {
  it("saves a key write-only, clears the input and never shows or stores it", async () => {
    api.route("PUT", "/api/v1/ai/providers/gemini/key", () => {
      providers = [{ ...providers[0], key_configured: true, key_updated_at: "2026-11-21T11:00:00Z" }, providers[1]];
      return { provider_id: "gemini", key_configured: true, key_updated_at: "2026-11-21T11:00:00Z" };
    });
    const log = vi.spyOn(console, "log");
    renderAt("/providers");
    const gemini = await card("Google Gemini");
    const input = within(gemini).getByLabelText("Add API key") as HTMLInputElement;
    expect(input.type).toBe("password");
    expect(input.value).toBe("");
    fireEvent.change(input, { target: { value: KEY } });
    fireEvent.click(within(gemini).getByRole("button", { name: "Save key" }));
    expect(await within(gemini).findByText("Key saved.")).toBeTruthy();
    expect(input.value).toBe("");
    const put = api.calls.find((c) => c.method === "PUT")!;
    expect(put.path).toBe("/api/v1/ai/providers/gemini/key");
    expect(put.body).toEqual({ api_key: KEY });
    expect(api.calls.every((c) => !c.path.includes(KEY))).toBe(true);
    expect(await within(gemini).findByText("Key configured")).toBeTruthy();
    expect((within(gemini).getByLabelText("Replace API key") as HTMLInputElement).value).toBe("");
    expect(log).not.toHaveBeenCalled();
    noKeyAnywhere();
  });

  it("replaces an existing key", async () => {
    providers = [provider({ key_configured: true }), providers[1]];
    api.route("PUT", "/api/v1/ai/providers/gemini/key", () => ({
      provider_id: "gemini", key_configured: true, key_updated_at: "2026-11-21T11:00:00Z",
    }));
    renderAt("/providers");
    const gemini = await card("Google Gemini");
    fireEvent.change(within(gemini).getByLabelText("Replace API key"), { target: { value: KEY } });
    fireEvent.click(within(gemini).getByRole("button", { name: "Replace key" }));
    expect(await within(gemini).findByText("Key replaced.")).toBeTruthy();
    noKeyAnywhere();
  });

  it("keeps the key out of failure messages", async () => {
    api.route("PUT", "/api/v1/ai/providers/gemini/key", () => new Reply(503, { detail: `store down ${KEY}` }));
    renderAt("/providers");
    const gemini = await card("Google Gemini");
    fireEvent.change(within(gemini).getByLabelText("Add API key"), { target: { value: KEY } });
    fireEvent.click(within(gemini).getByRole("button", { name: "Save key" }));
    expect(await within(gemini).findByText("The request failed.")).toBeTruthy();
    expect((within(gemini).getByLabelText("Add API key") as HTMLInputElement).value).toBe("");
    expect(document.body.innerHTML).not.toContain(KEY);
  });

  it("shows the backend's safe message for a rejected key", async () => {
    api.route("PUT", "/api/v1/ai/providers/gemini/key", () => new Reply(503, {
      detail: "the OS credential store is unavailable",
    }));
    renderAt("/providers");
    const gemini = await card("Google Gemini");
    fireEvent.change(within(gemini).getByLabelText("Add API key"), { target: { value: KEY } });
    fireEvent.click(within(gemini).getByRole("button", { name: "Save key" }));
    expect(await within(gemini).findByText(/the OS credential store is unavailable/)).toBeTruthy();
    expect(document.body.innerHTML).not.toContain(KEY);
  });

  it("asks for confirmation before removing a key", async () => {
    providers = [provider({ key_configured: true }), providers[1]];
    api.route("DELETE", "/api/v1/ai/providers/gemini/key", () => {
      providers = [{ ...providers[0], key_configured: false }, providers[1]];
      return { provider_id: "gemini", key_configured: false, key_updated_at: null };
    });
    renderAt("/providers");
    const gemini = await card("Google Gemini");
    fireEvent.click(within(gemini).getByRole("button", { name: "Remove key" }));
    expect(api.calls.some((c) => c.method === "DELETE")).toBe(false);
    fireEvent.click(within(gemini).getByRole("button", { name: "Keep key" }));
    expect(api.calls.some((c) => c.method === "DELETE")).toBe(false);
    fireEvent.click(within(gemini).getByRole("button", { name: "Remove key" }));
    fireEvent.click(within(gemini).getByRole("button", { name: "Yes, remove key" }));
    expect(await within(gemini).findByText("Key removed.")).toBeTruthy();
    const deleted = api.calls.find((c) => c.method === "DELETE")!;
    expect(deleted.headers["Content-Type"]).toBe("application/json");
    expect(await within(gemini).findByText("No key")).toBeTruthy();
  });
});

describe("connection tests", () => {
  it("cannot start without an enabled provider and a key", async () => {
    renderAt("/providers");
    const gemini = await card("Google Gemini");
    expect((within(gemini).getByRole("button", { name: "Test connection" }) as HTMLButtonElement).disabled).toBe(true);
    expect(within(gemini).getByText("Add an API key first.")).toBeTruthy();
    expect(within(await card("OpenRouter")).getByText("Enable the provider first.")).toBeTruthy();
  });

  it("starts a test job, polls its status through the jobs API and refreshes the provider", async () => {
    providers = [provider({ key_configured: true }), providers[1]];
    let state: Record<string, unknown> = job({ id: "job_t1", type: "ai.provider_test", status: "queued", payload: { provider_id: "gemini", timeout_seconds: 30 } });
    api.route("POST", "/api/v1/ai/providers/gemini/test", () => ({
      job_id: "job_t1", status: "queued", status_url: "/api/v1/jobs/job_t1",
    }));
    api.route("GET", "/api/v1/jobs/job_t1", () => state);
    renderAt("/providers");
    const gemini = await card("Google Gemini");
    expect(within(gemini).getByText(/does not check whether each model is available/)).toBeTruthy();
    fireEvent.click(within(gemini).getByRole("button", { name: "Test connection" }));
    expect(await within(gemini).findByRole("link", { name: "job_t1" })).toBeTruthy();
    expect(await within(gemini).findByText("Queued")).toBeTruthy();
    expect(api.calls.find((c) => c.method === "POST")!.body).toEqual({});

    state = { ...state, status: "succeeded", result: { provider_id: "gemini", status: "succeeded" } };
    providers = [{ ...providers[0], last_test_status: "succeeded", last_tested_at: "2026-11-21T12:00:00Z" }, providers[1]];
    expect(await within(gemini).findByText("Succeeded", {}, { timeout: 5000 })).toBeTruthy();
    expect(await within(gemini).findByText(/Last test passed/, {}, { timeout: 5000 })).toBeTruthy();
    expect(within(gemini).getByRole("button", { name: "Run a new test" })).toBeTruthy();
    const posts = api.calls.filter((c) => c.method === "POST");
    expect(posts).toHaveLength(1); // never retried or restarted automatically
  });

  it("shows a failed test with the safe error and lets the user start a new one", async () => {
    providers = [provider({ key_configured: true }), providers[1]];
    api.route("POST", "/api/v1/ai/providers/gemini/test", () => ({
      job_id: "job_t2", status: "queued", status_url: "/api/v1/jobs/job_t2",
    }));
    api.route("GET", "/api/v1/jobs/job_t2", () => job({
      id: "job_t2", type: "ai.provider_test", status: "failed",
      error: "ProviderTestFailed: provider test failed (timeout): The AI provider request timed out; its remote outcome may be unknown.",
    }));
    renderAt("/providers");
    const gemini = await card("Google Gemini");
    fireEvent.click(within(gemini).getByRole("button", { name: "Test connection" }));
    expect(await within(gemini).findByText("Failed")).toBeTruthy();
    expect(within(gemini).getByText(/provider test failed \(timeout\)/)).toBeTruthy();
    expect(within(gemini).queryByRole("button", { name: "Cancel test" })).toBeNull();
    expect((within(gemini).getByRole("button", { name: "Run a new test" }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("cancels a running test and shows the cancelled state", async () => {
    providers = [provider({ key_configured: true }), providers[1]];
    let state: Record<string, unknown> = job({ id: "job_t3", type: "ai.provider_test", status: "running" });
    api.route("POST", "/api/v1/ai/providers/gemini/test", () => ({
      job_id: "job_t3", status: "queued", status_url: "/api/v1/jobs/job_t3",
    }));
    api.route("GET", "/api/v1/jobs/job_t3", () => state);
    api.route("POST", "/api/v1/jobs/job_t3/cancel", () => {
      state = { ...state, status: "cancelled", cancel_requested: true, error: "cancelled by the user" };
      return state;
    });
    renderAt("/providers");
    const gemini = await card("Google Gemini");
    fireEvent.click(within(gemini).getByRole("button", { name: "Test connection" }));
    fireEvent.click(await within(gemini).findByRole("button", { name: "Cancel test" }));
    expect(await within(gemini).findByText("Cancelled", {}, { timeout: 5000 })).toBeTruthy();
  });

  it("shows a refused test request", async () => {
    providers = [provider({ key_configured: true }), providers[1]];
    api.route("POST", "/api/v1/ai/providers/gemini/test", () => new Reply(409, { detail: "provider is disabled" }));
    renderAt("/providers");
    fireEvent.click(within(await card("Google Gemini")).getByRole("button", { name: "Test connection" }));
    expect(await screen.findByText("provider is disabled")).toBeTruthy();
  });

  it("hides the retry action for a finished provider test on the job page", async () => {
    api.route("GET", "/api/v1/jobs/job_t4", () => ({ ...job({ id: "job_t4", type: "ai.provider_test", status: "failed" }), steps: [] }));
    api.route("GET", "/api/v1/jobs/job_t4/logs", () => ({ logs: [], next_after: 0 }));
    renderAt("/jobs/job_t4");
    expect(await screen.findByText(/Connection tests are not retried/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Retry as a new job" })).toBeNull();
  });
});

describe("models and default", () => {
  beforeEach(() => {
    api.route("GET", "/api/v1/ai/default-model", () => ({ model_id: null, provider_id: null, updated_at: null, usable: false }));
  });

  it("renders the catalog with honest availability and selection restrictions", async () => {
    api.route("GET", "/api/v1/ai/models", () => [
      model(),
      model({ id: "gemini-3.5-flash-lite", display_name: "Gemini 3.5 Flash-Lite", enabled: false }),
      model({ id: "openai/gpt-4o-mini", provider_id: "openrouter", display_name: "GPT-4o mini", registered: false, enabled: false, pricing_tier: "paid" }),
    ]);
    renderAt("/providers/models");
    expect(await screen.findByText("No default model is selected.")).toBeTruthy();
    const rows = screen.getAllByRole("row");
    const flash = rows.find((row) => row.textContent?.includes("gemini-3.8-flash"))!;
    expect(within(flash).getByText("Availability unknown")).toBeTruthy();
    expect(within(flash).getByText("not documented")).toBeTruthy(); // null limit is not zero
    expect((within(flash).getByRole("button", { name: "Set as default" }) as HTMLButtonElement).disabled).toBe(false);
    const lite = rows.find((row) => row.textContent?.includes("gemini-3.5-flash-lite"))!;
    expect((within(lite).getByRole("button", { name: "Set as default" }) as HTMLButtonElement).disabled).toBe(true);
    expect(within(lite).getByText("This model is disabled.")).toBeTruthy();
    const mini = rows.find((row) => row.textContent?.includes("openai/gpt-4o-mini"))!;
    expect(within(mini).getByText("Enable the provider to select this model.")).toBeTruthy();
    expect(within(mini).getByText("paid")).toBeTruthy();
    expect(screen.queryByText("Available")).toBeNull();
  });

  it("selects a default and explains that an unknown-availability model is not usable", async () => {
    let current = { model_id: null as string | null, provider_id: null as string | null, updated_at: null as string | null, usable: false };
    let models = [model()];
    api.route("GET", "/api/v1/ai/models", () => models);
    api.route("GET", "/api/v1/ai/default-model", () => current);
    api.route("PUT", "/api/v1/ai/default-model", () => {
      current = { model_id: "gemini-3.8-flash", provider_id: "gemini", updated_at: "2026-11-21T12:00:00Z", usable: false };
      models = [model({ is_default: true })];
      return current;
    });
    renderAt("/providers/models");
    fireEvent.click(await screen.findByRole("button", { name: "Set as default" }));
    expect(await screen.findByText(/Not usable for generation yet/)).toBeTruthy();
    expect(api.calls.find((c) => c.method === "PUT")!.body).toEqual({ model_id: "gemini-3.8-flash" });
    expect(screen.queryByText("Metadata confirmed")).toBeNull();
  });

  it("labels an unavailable model as not available for text generation, not as missing", async () => {
    api.route("GET", "/api/v1/ai/models", () => [model({ availability: "unavailable" })]);
    renderAt("/providers/models");
    expect(await screen.findByText("Not available for text generation")).toBeTruthy();
    expect(screen.queryByText(/not found by provider/i)).toBeNull();
  });

  it("labels metadata availability without claiming generation access", async () => {
    api.route("GET", "/api/v1/ai/models", () => [model({ availability: "available", is_default: true })]);
    api.route("GET", "/api/v1/ai/default-model", () => ({
      model_id: "gemini-3.8-flash", provider_id: "gemini", updated_at: "2026-11-21T12:00:00Z", usable: true,
    }));
    renderAt("/providers/models");
    expect(await screen.findByText("Listed by provider metadata")).toBeTruthy();
    expect(await screen.findByText("Metadata confirmed")).toBeTruthy();
    expect(screen.getByText(/only known when a request is made/)).toBeTruthy();
    expect(screen.queryByText(/Ready for generation/)).toBeNull();
    expect(document.body.textContent).not.toMatch(/generation (is )?(confirmed|verified)/i);
  });

  it("shows the backend's refusal of a default", async () => {
    api.route("GET", "/api/v1/ai/models", () => [model()]);
    api.route("PUT", "/api/v1/ai/default-model", () => new Reply(409, { detail: "the model's provider is disabled" }));
    renderAt("/providers/models");
    fireEvent.click(await screen.findByRole("button", { name: "Set as default" }));
    expect(await screen.findByText(/the model's provider is disabled/)).toBeTruthy();
  });
});

describe("usage and costs", () => {
  beforeEach(() => {
    api.route("GET", "/api/v1/ai/models", () => [model()]);
  });

  it("shows currency-separated totals and keeps unknown values distinct from zero", async () => {
    api.route("GET", "/api/v1/ai/usage/summary", () => ({
      since: null, until: null,
      groups: [
        {
          provider_id: "gemini", model_id: "gemini-3.8-flash", attempts: 3, succeeded: 2, input_tokens: 150,
          output_tokens: 0, attempts_with_unknown_usage: 1, attempts_with_unknown_cost: 1,
          costs: [
            { currency: "EUR", cost_nano_units: 700, attempts: 1 },
            { currency: "USD", cost_nano_units: 1_234_500_000, attempts: 1 },
          ],
        },
        {
          provider_id: "gemini", model_id: null, attempts: 1, succeeded: 1, input_tokens: null, output_tokens: null,
          attempts_with_unknown_usage: 1, attempts_with_unknown_cost: 1, costs: [],
        },
      ],
    }));
    api.route("GET", "/api/v1/ai/usage", () => ({
      usage: [
        usageRow(),
        usageRow({ id: "00000000-0000-0000-0000-000000000002", model_id: "gemini-3.8-flash", purpose: "script_draft",
          input_tokens: 0, output_tokens: 0, cost_nano_units: 0, currency: "USD", cost_source: "configured_price" }),
      ],
      next_cursor: null,
    }));
    renderAt("/providers/usage");
    const totals = await screen.findByLabelText("Known cost by currency");
    expect(totals.textContent).toContain("0.0000007EUR · known cost");
    expect(totals.textContent).toContain("1.2345USD · known cost");
    expect(totals.textContent).toContain("2attempts with unknown cost");
    expect(screen.getByText("none (connection tests)")).toBeTruthy();
    expect(screen.getAllByText("unknown / unknown", { selector: "td" }).length).toBeGreaterThan(0);
    const rows = screen.getAllByRole("row");
    const probe = rows.find((row) => row.textContent?.includes("provider_test"))!;
    expect(probe.textContent).toContain("unknown / unknown");
    expect(within(probe).getByText("unknown")).toBeTruthy(); // null cost is not 0
    const zero = rows.find((row) => row.textContent?.includes("script_draft"))!;
    expect(zero.textContent).toContain("0 / 0");
    expect(zero.textContent).toContain("0.00 USD"); // a real zero stays zero
  });

  it("pages with the server cursor and applies filters", async () => {
    api.route("GET", "/api/v1/ai/usage/summary", () => ({ since: null, until: null, groups: [] }));
    api.route("GET", "/api/v1/ai/usage", (url) => {
      const cursor = url.searchParams.get("cursor");
      return cursor
        ? { usage: [usageRow({ id: "00000000-0000-0000-0000-000000000009", purpose: "older_row" })], next_cursor: null }
        : { usage: [usageRow()], next_cursor: "2026-11-21T10:00:00.000000Z~00000000-0000-0000-0000-000000000001" };
    });
    renderAt("/providers/usage");
    expect(await screen.findByText("No AI usage recorded yet.")).toBeTruthy();
    fireEvent.click(await screen.findByRole("button", { name: "Older" }));
    expect(await screen.findByText("older_row")).toBeTruthy();
    expect(api.calls.some((c) => c.path.includes("cursor=2026-11-21T10%3A00%3A00.000000Z%7E"))).toBe(true);
    expect((screen.getByRole("button", { name: "Older" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByRole("button", { name: "Newer" }));
    await waitFor(() => expect(screen.queryByText("older_row")).toBeNull());

    fireEvent.change(screen.getByLabelText("Outcome"), { target: { value: "failed" } });
    fireEvent.change(screen.getByLabelText("Provider"), { target: { value: "gemini" } });
    await waitFor(() =>
      expect(api.calls.some((c) => c.path.startsWith("/api/v1/ai/usage?") && c.path.includes("outcome=failed")
        && c.path.includes("provider=gemini") && !c.path.includes("cursor="))).toBe(true),
    );
  });

  it("shows empty and error states", async () => {
    api.route("GET", "/api/v1/ai/usage/summary", () => new Reply(500, { detail: "summary broke" }));
    api.route("GET", "/api/v1/ai/usage", () => ({ usage: [], next_cursor: null }));
    renderAt("/providers/usage");
    expect(await screen.findByText(/The usage summary is unavailable: summary broke/)).toBeTruthy();
    expect(await screen.findByText("No matching usage records.")).toBeTruthy();
  });
});

describe("formatting", () => {
  it("formats fixed-point costs exactly and never turns unknown into zero", () => {
    expect(formatNanoUnits(1_000_000_000)).toBe("1.00");
    expect(formatNanoUnits(1)).toBe("0.000000001");
    expect(formatNanoUnits(9_007_199_254_740_991n)).toBe("9007199.254740991");
    expect(formatCost(null, "USD")).toBe("unknown");
    expect(formatCost(0, "USD")).toBe("0.00 USD");
    expect(formatTokens(null)).toBe("unknown");
    expect(formatTokens(0)).toBe("0");
  });
});

describe("settings", () => {
  it("summarises providers and links to the manager without key material", async () => {
    providers = [provider({ key_configured: true }), providers[1]];
    api.route("GET", "/api/v1/diagnostics", () => new Reply(500, {}));
    renderAt("/settings");
    const table = await screen.findByLabelText("AI providers");
    await waitFor(() => expect(table.textContent).toContain("key configured"));
    expect(table.textContent).toContain("disabled");
    const main = screen.getByRole("main");
    expect(within(main).getByRole("link", { name: "AI Provider Manager" }).getAttribute("href")).toBe("/providers");
  });
});
