import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { resetSession, type AiProvider } from "../../api/client";
import { AppRoutes } from "../../app/App";
import { installFakeApi, job, Reply, type FakeApi } from "../../test/fakeApi";

/** Batch 8.5: model availability checks, the credential inventory and confirmed cleanup. */

const OPAQUE_HEX = "0123456789abcdef0123456789abcdef";
const TARGET = `GTA6MediaStudio:ai:v2:${OPAQUE_HEX}:gemini:${OPAQUE_HEX}`;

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

function provider(overrides: Record<string, unknown> = {}): AiProvider {
  return {
    id: "gemini", display_name: "Google Gemini", enabled: true, key_configured: true, key_updated_at: null,
    last_test_status: null, last_tested_at: null, last_test_error_code: null, ...overrides,
  } as AiProvider;
}

function model(overrides: Record<string, unknown> = {}) {
  const providerId = (overrides.provider_id as string | undefined) ?? "gemini";
  return {
    id: "gemini-3.8-flash", provider_id: "gemini", provider_model_id: "gemini-3.8-flash",
    display_name: "Gemini 3.8 Flash", registered: true, curated: true, enabled: true, availability: "unknown",
    context_window_tokens: null, max_output_tokens: null, pricing_tier: null, price_configured: false,
    is_default: false, last_validated_at: null, check_supported: providerId === "gemini", ...overrides,
  };
}

function providerCredentials(overrides: Record<string, unknown> = {}) {
  return {
    provider_id: "gemini", active: "present", active_legacy: false, unused: 0, unused_recent: 0,
    unused_unknown_time: 0, unused_cleanable: 0, oldest_unused_written_at: null, ...overrides,
  };
}

function report(overrides: Record<string, unknown> = {}) {
  return {
    providers: [providerCredentials(), providerCredentials({ provider_id: "openrouter", active: "none" })],
    unregistered_provider: 0, legacy_uncertain: 0, unrecognized: 0, checked_at: "2026-11-21T12:00:00Z",
    cleanup_enabled: true,
    ...overrides,
  };
}

let api: FakeApi;
let providers: AiProvider[];

beforeEach(() => {
  resetSession();
  api = installFakeApi();
  providers = [provider(), provider({ id: "openrouter", display_name: "OpenRouter", key_configured: false })];
  api.route("GET", "/api/v1/ai/providers", () => providers);
  api.route("GET", "/api/v1/ai/default-model", () => ({ model_id: null, provider_id: null, updated_at: null, usable: false }));
  api.route("GET", "/api/v1/ai/credentials/ownership", () => ownership());
});

function ownership(overrides: Record<string, unknown> = {}) {
  return {
    status: "owned", legacy_access: true, standard_location: true, original_present: false, can_confirm: false,
    can_register_independent: false, can_transfer: false, legacy_claimable: false,
    message: "This installation owns its AI credentials.", ...overrides,
  };
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const posts = (path: string) => api.calls.filter((c) => c.method === "POST" && c.path === path);
const gets = (path: string) => api.calls.filter((c) => c.method === "GET" && c.path === path);
const row = (text: string) => screen.getAllByRole("row").find((item) => item.textContent?.includes(text))!;

// --------------------------------------------------------------------------- model checks

describe("model availability checks", () => {
  function startCheck(result: Record<string, unknown> | null, status = "succeeded", extra: Record<string, unknown> = {}) {
    let state: Record<string, unknown> = job({ id: "job_m1", type: "ai.model_check", status: "running", max_attempts: 1 });
    api.route("POST", "/api/v1/ai/models/check", () => ({ job_id: "job_m1", status: "queued", status_url: "/api/v1/jobs/job_m1" }));
    api.route("GET", "/api/v1/jobs/job_m1", () => state);
    return {
      finish: () => { state = { ...state, status, result, ...extra }; },
      setState: (next: Record<string, unknown>) => { state = { ...state, ...next }; },
      get: () => state,
    };
  }

  it("starts a metadata check, follows the job and refreshes the catalog without claiming generation access", async () => {
    let models = [model()];
    api.route("GET", "/api/v1/ai/models", () => models);
    const check = startCheck({ model_id: "gemini-3.8-flash", availability: "available", reason: null, recorded: true });
    renderAt("/providers/models");
    fireEvent.click(await screen.findByRole("button", { name: "Check availability: Gemini 3.8 Flash" }));
    expect(await screen.findByRole("link", { name: "job_m1" })).toBeTruthy();
    expect(posts("/api/v1/ai/models/check")[0].body).toEqual({ model_id: "gemini-3.8-flash" });

    const before = gets("/api/v1/ai/models").length;
    models = [model({ availability: "available", last_validated_at: "2026-11-21T12:05:00Z" })];
    check.finish();
    expect(await screen.findByText(/does not confirm that this key may generate/, {}, { timeout: 5000 })).toBeTruthy();
    expect(await screen.findByText("Listed by provider metadata")).toBeTruthy();
    expect(screen.getByText(/^Checked /)).toBeTruthy();
    await waitFor(() => expect(gets("/api/v1/ai/models").length).toBeGreaterThan(before));
    expect(posts("/api/v1/ai/models/check")).toHaveLength(1); // never repeated automatically
    expect(document.body.textContent).not.toMatch(/generation (is )?(confirmed|verified)/i);
  });

  it.each([
    ["not_found", /reported this model as not found/],
    ["no_text_generation", /exists, but its metadata does not offer text generation/],
  ])("explains an unavailable result with reason %s", async (reason, text) => {
    api.route("GET", "/api/v1/ai/models", () => [model()]);
    const check = startCheck({ model_id: "gemini-3.8-flash", availability: "unavailable", reason, recorded: true });
    check.finish();
    renderAt("/providers/models");
    fireEvent.click(await screen.findByRole("button", { name: /Check availability/ }));
    expect(await screen.findByText(text, {}, { timeout: 5000 })).toBeTruthy();
    expect(screen.queryByText(/was not saved/)).toBeNull();
  });

  it("says when a key change prevented the result from being saved", async () => {
    api.route("GET", "/api/v1/ai/models", () => [model()]);
    startCheck({ model_id: "gemini-3.8-flash", availability: "available", reason: null, recorded: false }).finish();
    renderAt("/providers/models");
    fireEvent.click(await screen.findByRole("button", { name: /Check availability/ }));
    expect(await screen.findByText(/API key changed during the check/, {}, { timeout: 5000 })).toBeTruthy();
  });

  it("shows an inconclusive failed check with the safe error", async () => {
    api.route("GET", "/api/v1/ai/models", () => [model()]);
    startCheck(null, "failed", {
      error: "ModelCheckFailed: model check failed (timeout): The AI provider request timed out.",
    }).finish();
    renderAt("/providers/models");
    fireEvent.click(await screen.findByRole("button", { name: /Check availability/ }));
    expect(await screen.findByText(/model check failed \(timeout\)/, {}, { timeout: 5000 })).toBeTruthy();
    expect(screen.getByText(/Inconclusive: the model's availability was left unchanged/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Check again: Gemini 3.8 Flash" })).toBeTruthy();
  });

  it("cancels a running check", async () => {
    api.route("GET", "/api/v1/ai/models", () => [model()]);
    const check = startCheck(null);
    api.route("POST", "/api/v1/jobs/job_m1/cancel", () => {
      check.setState({ status: "cancelled", cancel_requested: true, error: "cancelled by the user" });
      return check.get();
    });
    renderAt("/providers/models");
    fireEvent.click(await screen.findByRole("button", { name: /Check availability/ }));
    fireEvent.click(await screen.findByRole("button", { name: "Cancel check" }));
    expect(await screen.findByText(/Cancelled\. The availability shown is the last recorded result/, {}, { timeout: 5000 })).toBeTruthy();
  });

  it("keeps OpenRouter models unverifiable and never offers a check for them", async () => {
    providers = [provider(), provider({ id: "openrouter", display_name: "OpenRouter" })];
    api.route("GET", "/api/v1/ai/models", () => [
      model({ id: "openai/gpt-4o-mini", provider_id: "openrouter", display_name: "GPT-4o mini" }),
    ]);
    renderAt("/providers/models");
    expect(await screen.findByText(/Cannot be verified yet: whether OpenRouter can serve this model/)).toBeTruthy();
    expect(within(row("openai/gpt-4o-mini")).getByText("Availability unknown")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Check availability/ })).toBeNull();
  });

  it("explains why a check cannot start and shows a refused request", async () => {
    providers = [provider({ key_configured: false }), providers[1]];
    api.route("GET", "/api/v1/ai/models", () => [model(), model({ id: "gemini-3.5-flash-lite", display_name: "Lite" })]);
    renderAt("/providers/models");
    const button = (await screen.findByRole("button", { name: "Check availability: Gemini 3.8 Flash" })) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    expect(within(row("gemini-3.8-flash")).getByText("Add an API key first.")).toBeTruthy();

    cleanup();
    providers = [provider(), providers[1]];
    api.route("POST", "/api/v1/ai/models/check", () => new Reply(409, { detail: "the model is disabled" }));
    renderAt("/providers/models");
    fireEvent.click(await screen.findByRole("button", { name: "Check availability: Gemini 3.8 Flash" }));
    expect(await screen.findByText(/The check could not start: the model is disabled/)).toBeTruthy();
  });
});

// --------------------------------------------------------------------------- credential inventory and cleanup

describe("stored credentials", () => {
  const panel = async () => (await screen.findByRole("heading", { name: "Stored credentials" })).closest("article")!;

  it("shows counts per provider without any identifier and never deletes on open", async () => {
    api.route("GET", "/api/v1/ai/credentials", () => report({
      providers: [
        providerCredentials({ unused: 4, unused_recent: 1, unused_unknown_time: 1, unused_cleanable: 2,
                              oldest_unused_written_at: "2026-11-01T10:00:00Z" }),
        providerCredentials({ provider_id: "openrouter", active: "missing" }),
      ],
      legacy_uncertain: 3, unregistered_provider: 1, unrecognized: 2,
    }));
    renderAt("/providers");
    const card = await panel();
    const gemini = await within(card).findByRole("row", { name: /Google Gemini/ });
    expect(within(gemini).getByText("Configured key stored")).toBeTruthy();
    expect(within(gemini).getAllByRole("cell").map((cell) => cell.textContent).slice(1, 4)).toEqual(["4", "1", "1"]);
    expect(within(gemini).getByRole("button", { name: "Clean up 2…" })).toBeTruthy();
    const openrouter = within(card).getByRole("row", { name: /OpenRouter/ });
    expect(within(openrouter).getByText("Configured key missing")).toBeTruthy();
    expect(within(openrouter).getByText(/Add the key again/)).toBeTruthy();
    expect(card.textContent).toMatch(/owner uncertain, never cleaned up\): 3/);
    expect(card.textContent).toMatch(/does not know: 1/);
    expect(card.textContent).toMatch(/Unrecognized entries: 2/);
    expect(document.body.innerHTML).not.toContain(OPAQUE_HEX);
    expect(document.body.innerHTML).not.toContain("GTA6MediaStudio:ai");
    expect(api.calls.filter((c) => c.method !== "GET")).toHaveLength(0);
  });

  it("offers no cleanup when nothing is old enough, and explains a legacy configured key", async () => {
    api.route("GET", "/api/v1/ai/credentials", () => report({
      providers: [providerCredentials({ unused: 2, unused_recent: 1, unused_unknown_time: 1, active_legacy: true })],
      legacy_uncertain: 5,
    }));
    renderAt("/providers");
    const card = await panel();
    expect(await within(card).findByText("2 kept for now")).toBeTruthy();
    expect(within(card).getByText(/older shared format; it works/)).toBeTruthy();
    expect(within(card).queryByRole("button", { name: /Clean up/ })).toBeNull();
  });

  it("shows empty and error states", async () => {
    api.route("GET", "/api/v1/ai/credentials", () => report({
      providers: [providerCredentials({ active: "none" }), providerCredentials({ provider_id: "openrouter", active: "none" })],
    }));
    renderAt("/providers");
    expect(await within(await panel()).findByText("No credentials are stored for this installation.")).toBeTruthy();
    cleanup();
    api.route("GET", "/api/v1/ai/credentials", () => new Reply(503, { detail: "the OS credential store is unavailable" }));
    renderAt("/providers");
    expect(await screen.findByText(/inventory is unavailable: the OS credential store is unavailable/)).toBeTruthy();
  });

  it("asks for confirmation in an accessible dialog; Escape and Keep them do nothing", async () => {
    api.route("GET", "/api/v1/ai/credentials", () => report({
      providers: [providerCredentials({ unused: 2, unused_cleanable: 2 })],
    }));
    renderAt("/providers");
    const trigger = await within(await panel()).findByRole("button", { name: "Clean up 2…" });
    trigger.focus();
    fireEvent.click(trigger);
    const dialog = await screen.findByRole("dialog", { name: "Delete unused Google Gemini credentials?" });
    expect(dialog.getAttribute("aria-modal")).toBe("true");
    expect(dialog.textContent).toMatch(/permanently deletes 2 unused credentials of Google Gemini/);
    expect(dialog.textContent).toMatch(/older shared format, which another installation may own/);
    const keep = within(dialog).getByRole("button", { name: "Keep them" });
    const confirm = within(dialog).getByRole("button", { name: "Delete unused credentials" });
    expect(document.activeElement).toBe(keep); // the safe choice has focus

    // Focus stays inside the dialog.
    confirm.focus();
    fireEvent.keyDown(dialog, { key: "Tab" });
    expect(document.activeElement).toBe(keep);
    fireEvent.keyDown(dialog, { key: "Tab", shiftKey: true });
    expect(document.activeElement).toBe(confirm);

    fireEvent.keyDown(dialog, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(document.activeElement).toBe(trigger); // focus returns to the opener
    fireEvent.click(trigger);
    fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Keep them" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(posts("/api/v1/ai/credentials/cleanup")).toHaveLength(0);
  });

  it("runs a confirmed cleanup, reports the counts and refreshes the inventory", async () => {
    let current = report({ providers: [providerCredentials({ unused: 3, unused_recent: 1, unused_cleanable: 2 })] });
    api.route("GET", "/api/v1/ai/credentials", () => current);
    let state: Record<string, unknown> = job({ id: "job_c1", type: "ai.credential_cleanup", status: "running", max_attempts: 1 });
    api.route("POST", "/api/v1/ai/credentials/cleanup", () => ({ job_id: "job_c1", status: "queued", status_url: "/api/v1/jobs/job_c1" }));
    api.route("GET", "/api/v1/jobs/job_c1", () => state);
    renderAt("/providers");
    fireEvent.click(await within(await panel()).findByRole("button", { name: "Clean up 2…" }));
    fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Delete unused credentials" }));
    expect(await screen.findByRole("link", { name: "job_c1" })).toBeTruthy();
    expect(posts("/api/v1/ai/credentials/cleanup")[0].body).toEqual({ provider_id: "gemini", confirm: true });
    expect(screen.queryByRole("dialog")).toBeNull();

    const before = gets("/api/v1/ai/credentials").length;
    current = report({ providers: [providerCredentials({ unused: 1, unused_recent: 1 })] });
    state = { ...state, status: "succeeded", result: {
      provider_id: "gemini", deleted: 2, skipped_recent: 1, skipped_unknown_time: 0, skipped_active: 0, failed: 1,
    } };
    expect(await screen.findByText("Removed 2 unused credentials.", {}, { timeout: 5000 })).toBeTruthy();
    expect(screen.getByText("Kept 1 written in the last 10 minutes.")).toBeTruthy();
    expect(screen.getByText(/1 credential could not be removed/)).toBeTruthy();
    await waitFor(() => expect(gets("/api/v1/ai/credentials").length).toBeGreaterThan(before));
    expect(await screen.findByText("1 kept for now")).toBeTruthy();
    expect(posts("/api/v1/ai/credentials/cleanup")).toHaveLength(1);
    expect(document.body.innerHTML).not.toContain(TARGET);
  });

  it("cancels a running cleanup and reports a failed one", async () => {
    api.route("GET", "/api/v1/ai/credentials", () => report({
      providers: [providerCredentials({ unused: 1, unused_cleanable: 1 })],
    }));
    let state: Record<string, unknown> = job({ id: "job_c2", type: "ai.credential_cleanup", status: "running" });
    api.route("POST", "/api/v1/ai/credentials/cleanup", () => ({ job_id: "job_c2", status: "queued", status_url: "/api/v1/jobs/job_c2" }));
    api.route("GET", "/api/v1/jobs/job_c2", () => state);
    api.route("POST", "/api/v1/jobs/job_c2/cancel", () => {
      state = { ...state, status: "cancelled", cancel_requested: true, error: "cancelled by the user" };
      return state;
    });
    renderAt("/providers");
    fireEvent.click(await within(await panel()).findByRole("button", { name: "Clean up 1…" }));
    fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Delete unused credentials" }));
    fireEvent.click(await screen.findByRole("button", { name: "Cancel cleanup" }));
    expect(await screen.findByText(/Credentials not yet handled were kept/, {}, { timeout: 5000 })).toBeTruthy();

    cleanup();
    state = job({ id: "job_c2", type: "ai.credential_cleanup", status: "failed",
                  error: "CredentialCleanupFailed: the OS credential store is unavailable" });
    renderAt("/providers");
    fireEvent.click(await within(await panel()).findByRole("button", { name: "Clean up 1…" }));
    fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Delete unused credentials" }));
    expect(await screen.findByText(/CredentialCleanupFailed: the OS credential store is unavailable/)).toBeTruthy();
    expect(screen.getByText(/Nothing more was removed/)).toBeTruthy();
  });

  it("shows a refused cleanup request", async () => {
    api.route("GET", "/api/v1/ai/credentials", () => report({
      providers: [providerCredentials({ unused: 1, unused_cleanable: 1 })],
    }));
    api.route("POST", "/api/v1/ai/credentials/cleanup", () => new Reply(503, { detail: "the OS credential store is unavailable" }));
    renderAt("/providers");
    fireEvent.click(await within(await panel()).findByRole("button", { name: "Clean up 1…" }));
    fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Delete unused credentials" }));
    expect(await screen.findByText(/The cleanup could not start: the OS credential store is unavailable/)).toBeTruthy();
  });
});

// --------------------------------------------------------------------------- credential ownership

describe("credential ownership", () => {
  const COPY_MESSAGE =
    "This data folder is a copy of another installation, which still owns these AI credentials. Register this " +
    "copy as an independent installation and add its API keys again.";

  it("locks the panel and never offers cleanup while ownership is unresolved", async () => {
    const current = ownership({ status: "foreign", original_present: true, can_register_independent: true,
                              legacy_access: false, standard_location: false, message: COPY_MESSAGE });
    api.route("GET", "/api/v1/ai/credentials/ownership", () => current);
    api.route("GET", "/api/v1/ai/credentials", () => report({
      providers: [providerCredentials({ unused: 2, unused_cleanable: 2 })],
    }));
    renderAt("/providers");
    const notice = await screen.findByRole("alert");
    expect(within(notice).getByRole("heading", { name: "AI credentials are locked" })).toBeTruthy();
    expect(within(notice).getByText(COPY_MESSAGE)).toBeTruthy();
    expect(within(notice).queryByRole("button", { name: /original installation/ })).toBeNull();
    expect(within(notice).queryByRole("button", { name: /Transfer/ })).toBeNull();
    expect(await screen.findByText(/Locked: this installation's credential ownership is not resolved/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Clean up/ })).toBeNull();
    expect(gets("/api/v1/ai/credentials")).toHaveLength(0);   // the inventory is not even requested
    expect(document.body.innerHTML).not.toMatch(/GTA6MediaStudio|HKEY|Software\|[0-9a-f]{32}/);
    expect(api.calls.filter((c) => c.method !== "GET")).toHaveLength(0);
  });

  it("registers a copy independently only after confirmation, then unlocks", async () => {
    let current = ownership({ status: "foreign", original_present: true, can_register_independent: true,
                              legacy_access: false, message: COPY_MESSAGE });
    api.route("GET", "/api/v1/ai/credentials/ownership", () => current);
    api.route("GET", "/api/v1/ai/credentials", () => report());
    api.route("POST", "/api/v1/ai/credentials/ownership/register-independent", () => {
      current = ownership({ legacy_access: false });
      return current;
    });
    renderAt("/providers");
    const notice = await screen.findByRole("alert");
    fireEvent.click(within(notice).getByRole("button", { name: "Register as an independent installation…" }));
    const dialog = await screen.findByRole("dialog", { name: "Register as an independent installation?" });
    expect(dialog.textContent).toMatch(/cleared and must be added again/);
    expect(dialog.textContent).toMatch(/No credential is deleted/);
    fireEvent.keyDown(dialog, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(posts("/api/v1/ai/credentials/ownership/register-independent")).toHaveLength(0);

    fireEvent.click(within(notice).getByRole("button", { name: "Register as an independent installation…" }));
    fireEvent.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Register independently" }));
    expect(await screen.findByText(/Add this installation's API keys again/)).toBeTruthy();
    expect(posts("/api/v1/ai/credentials/ownership/register-independent")[0].body).toEqual({ confirm: true });
    await waitFor(() => expect(gets("/api/v1/ai/credentials").length).toBeGreaterThan(0));
  });

  it("offers confirmation and transfer only when the backend allows them, and shows refusals", async () => {
    api.route("GET", "/api/v1/ai/credentials/ownership", () => ownership({
      status: "unconfirmed", can_confirm: true, can_register_independent: true, legacy_access: false,
      standard_location: false, message: "This installation uses a custom data folder whose AI credentials were never registered.",
    }));
    api.route("POST", "/api/v1/ai/credentials/ownership/confirm", () => new Reply(409, {
      detail: "The standard installation's database uses the same credentials, so this folder is its copy.",
    }));
    renderAt("/providers");
    const notice = await screen.findByRole("alert");
    expect(within(notice).queryByRole("button", { name: /Transfer/ })).toBeNull();
    fireEvent.click(within(notice).getByRole("button", { name: "This is the original installation…" }));
    const dialog = await screen.findByRole("dialog", { name: "Confirm this is the original installation?" });
    expect(dialog.textContent).toMatch(/not a copy of it/);
    expect(document.activeElement).toBe(within(dialog).getByRole("button", { name: "Cancel" }));
    fireEvent.click(within(dialog).getByRole("button", { name: "Yes, this is the original" }));
    expect(await screen.findByText(/Ownership was not changed: The standard installation's database/)).toBeTruthy();
  });

  it("explains keys from an older version for an owned custom installation", async () => {
    api.route("GET", "/api/v1/ai/credentials/ownership", () => ownership({
      legacy_access: false, legacy_claimable: true, can_confirm: true, standard_location: false,
    }));
    api.route("GET", "/api/v1/ai/credentials", () => report());
    renderAt("/providers");
    expect(await screen.findByRole("heading", { name: "Keys from an older version" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "This is the original installation…" })).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("fails closed when ownership cannot be checked", async () => {
    api.route("GET", "/api/v1/ai/credentials/ownership", () => new Reply(503, { detail: "the OS credential store is unavailable" }));
    api.route("GET", "/api/v1/ai/credentials", () => report({
      providers: [providerCredentials({ unused: 1, unused_cleanable: 1 })],
    }));
    renderAt("/providers");
    expect(await screen.findByText(/Credential ownership could not be checked/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Clean up/ })).toBeNull();
  });
});

// --------------------------------------------------------------------------- release option

describe("credential cleanup disabled in this release", () => {
  it("shows the read-only inventory without any cleanup control", async () => {
    api.route("GET", "/api/v1/ai/credentials", () => report({
      providers: [providerCredentials({ unused: 3, unused_cleanable: 3 })], cleanup_enabled: false,
    }));
    renderAt("/providers");
    expect(await screen.findAllByText("Cleanup is disabled in this release")).toHaveLength(1);
    expect(screen.getByText(/Removing unused credentials is disabled in this release/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Clean up/ })).toBeNull();
    expect(api.calls.filter((c) => c.method !== "GET")).toHaveLength(0);
  });
});
