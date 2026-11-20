import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  apiDelete,
  apiGet,
  apiPost,
  apiPut,
  type AiCredentialOwnership,
  type AiCredentialReport,
  type AiDefaultModel,
  type AiKeyStatus,
  type AiModel,
  type AiProvider,
  type AiProviderTest,
  type AiUsageList,
  type AiUsageQuery,
  type AiUsageSummary,
} from "./client";

const AI = "/api/v1/ai";
const providerPath = (id: string) => `${AI}/providers/${encodeURIComponent(id)}`;

function query(params: Record<string, string | number | null | undefined>): string {
  const search = new URLSearchParams();
  for (const [name, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== "") search.set(name, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : "";
}

export const useAiProviders = () =>
  useQuery({ queryKey: ["ai", "providers"], queryFn: () => apiGet<AiProvider[]>(`${AI}/providers`) });

export const useAiModels = () =>
  useQuery({ queryKey: ["ai", "models"], queryFn: () => apiGet<AiModel[]>(`${AI}/models`) });

export const useAiDefaultModel = () =>
  useQuery({ queryKey: ["ai", "default-model"], queryFn: () => apiGet<AiDefaultModel>(`${AI}/default-model`) });

/** Read-only credential inventory (counts only). Opening the page never deletes anything. */
export const useAiCredentials = (enabled = true) =>
  useQuery({
    queryKey: ["ai", "credentials"],
    queryFn: () => apiGet<AiCredentialReport>(`${AI}/credentials`),
    enabled,
  });

/** Whether this installation owns its AI credentials (no identifiers or paths are returned). */
export const useAiCredentialOwnership = () =>
  useQuery({
    queryKey: ["ai", "credential-ownership"],
    queryFn: () => apiGet<AiCredentialOwnership>(`${AI}/credentials/ownership`),
  });

export type OwnershipAction = "confirm" | "register-independent" | "transfer";

/** An explicit ownership change, sent only after the user confirmed it in a dialog. */
export const useOwnershipAction = () => {
  const invalidate = useInvalidateAi();
  return useMutation({
    mutationFn: (action: OwnershipAction) =>
      apiPost<AiCredentialOwnership>(`${AI}/credentials/ownership/${action}`, { confirm: true }),
    onSettled: invalidate,
  });
};

export const useAiUsage = (filters: AiUsageQuery) =>
  useQuery({
    queryKey: ["ai", "usage", filters],
    queryFn: () => apiGet<AiUsageList>(`${AI}/usage${query(filters)}`),
    placeholderData: keepPreviousData,
  });

export const useAiUsageSummary = (range: { since?: string; until?: string }) =>
  useQuery({
    queryKey: ["ai", "usage-summary", range],
    queryFn: () => apiGet<AiUsageSummary>(`${AI}/usage/summary${query(range)}`),
  });

/** Refresh every AI view after a configuration change (providers, models and default depend on each other). */
function useInvalidateAi() {
  const client = useQueryClient();
  return () => void client.invalidateQueries({ queryKey: ["ai"] });
}

export const useSetProviderEnabled = () => {
  const invalidate = useInvalidateAi();
  return useMutation({
    mutationFn: ({ id, enabled }: { id: string; enabled: boolean }) =>
      apiPut<AiProvider>(providerPath(id), { enabled }),
    onSettled: invalidate,
  });
};

export const useSetDefaultModel = () => {
  const invalidate = useInvalidateAi();
  return useMutation({
    mutationFn: (modelId: string) => apiPut<AiDefaultModel>(`${AI}/default-model`, { model_id: modelId }),
    onSettled: invalidate,
  });
};

export const useRemoveKey = () => {
  const invalidate = useInvalidateAi();
  return useMutation({
    mutationFn: (id: string) => apiDelete<AiKeyStatus>(`${providerPath(id)}/key`),
    onSettled: invalidate,
  });
};

export const useStartProviderTest = () => {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => apiPost<AiProviderTest>(`${providerPath(id)}/test`, {}),
    onSuccess: () => void client.invalidateQueries({ queryKey: ["dashboard"] }),
  });
};

/** Queue an ``ai.model_check`` job: one metadata request, no text generation. */
export const useStartModelCheck = () => {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (modelId: string) => apiPost<AiProviderTest>(`${AI}/models/check`, { model_id: modelId }),
    onSuccess: () => void client.invalidateQueries({ queryKey: ["dashboard"] }),
  });
};

/** Queue an ``ai.credential_cleanup`` job. Only called after the user confirmed in a dialog. */
export const useStartCredentialCleanup = () => {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (providerId: string) =>
      apiPost<AiProviderTest>(`${AI}/credentials/cleanup`, { provider_id: providerId, confirm: true }),
    onSuccess: () => void client.invalidateQueries({ queryKey: ["dashboard"] }),
  });
};

/**
 * Send an API key. Deliberately not a React Query mutation: mutation variables are kept in the
 * query client's cache, and a key must not outlive the request that submits it.
 */
export function saveProviderKey(id: string, apiKey: string): Promise<AiKeyStatus> {
  return apiPut<AiKeyStatus>(`${providerPath(id)}/key`, { api_key: apiKey });
}
