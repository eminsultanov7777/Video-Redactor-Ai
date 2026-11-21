import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  apiGet,
  apiPatch,
  apiPost,
  type Project,
  type ProjectCreateInput,
  type ProjectDetail,
  type ProjectList,
  type ProjectStatus,
  type ProjectUpdateInput,
  type ProjectVersionInput,
} from "./client";

const PROJECTS = "/api/v1/projects";

function listPath(status: ProjectStatus | "all", cursor?: string): string {
  const params = new URLSearchParams();
  params.set("limit", "50");
  if (status !== "all") params.set("status", status);
  if (cursor) params.set("cursor", cursor);
  return `${PROJECTS}?${params.toString()}`;
}

export const useProjects = (status: ProjectStatus | "all", cursor?: string) =>
  useQuery({
    queryKey: ["projects", status, cursor ?? null],
    queryFn: () => apiGet<ProjectList>(listPath(status, cursor)),
    placeholderData: keepPreviousData,
  });

export const useProject = (publicId: string) =>
  useQuery({
    queryKey: ["project", publicId],
    queryFn: () => apiGet<ProjectDetail>(`${PROJECTS}/${encodeURIComponent(publicId)}`),
    enabled: publicId.length > 0,
  });

function useInvalidateProjects() {
  const client = useQueryClient();
  return (projectId?: string) => {
    void client.invalidateQueries({ queryKey: ["projects"] });
    if (projectId) void client.invalidateQueries({ queryKey: ["project", projectId] });
  };
}

export const useCreateProject = () => {
  const invalidate = useInvalidateProjects();
  return useMutation({
    mutationFn: (body: ProjectCreateInput) => apiPost<Project>(PROJECTS, body),
    onSettled: () => invalidate(),
  });
};

export const useUpdateProject = () => {
  const invalidate = useInvalidateProjects();
  return useMutation({
    mutationFn: ({ id, body }: { id: string; body: ProjectUpdateInput }) =>
      apiPatch<Project>(`${PROJECTS}/${encodeURIComponent(id)}`, body),
    onSettled: (_data, _error, variables) => invalidate(variables.id),
  });
};

function useProjectVersionAction(action: "archive" | "unarchive") {
  const invalidate = useInvalidateProjects();
  return useMutation({
    mutationFn: ({ id, body }: { id: string; body: ProjectVersionInput }) =>
      apiPost<Project>(`${PROJECTS}/${encodeURIComponent(id)}/${action}`, body),
    onSettled: (_data, _error, variables) => invalidate(variables.id),
  });
}

export const useArchiveProject = () => useProjectVersionAction("archive");
export const useUnarchiveProject = () => useProjectVersionAction("unarchive");
