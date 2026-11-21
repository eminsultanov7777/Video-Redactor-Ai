import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { apiGet, apiPost } from "./client";
import type { components } from "./schema";

export type Project = components["schemas"]["ProjectOut"];
export type ProjectList = components["schemas"]["ProjectListOut"];
export type Source = components["schemas"]["SourceOut"];
export type SourceDetail = components["schemas"]["SourceDetailOut"];
export type SourceList = components["schemas"]["SourceListOut"];
export type SourceAdmitIn = components["schemas"]["SourceAdmitIn"];
export type Admission = components["schemas"]["AdmissionOut"];
export type Snapshot = components["schemas"]["SnapshotOut"];
export type SnapshotList = components["schemas"]["SnapshotListOut"];
export type SnapshotCaptureIn = components["schemas"]["SnapshotCaptureIn"];
export type Integrity = components["schemas"]["IntegrityOut"];
export type SnapshotContent = components["schemas"]["SnapshotContentOut"];

const id = (value: string) => encodeURIComponent(value);

export const useProjects = () =>
  useQuery({ queryKey: ["projects"], queryFn: () => apiGet<ProjectList>("/api/v1/projects?status=active&limit=200") });

export const useCreateProject = () => {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (name: string) => apiPost<Project>("/api/v1/projects", { name }),
    onSuccess: () => client.invalidateQueries({ queryKey: ["projects"] }),
  });
};

export const useProject = (projectId: string) =>
  useQuery({ queryKey: ["project", projectId], queryFn: () => apiGet<Project>(`/api/v1/projects/${id(projectId)}`) });

export const useSources = (projectId: string) =>
  useQuery({
    queryKey: ["sources", projectId],
    queryFn: () => apiGet<SourceList>(`/api/v1/projects/${id(projectId)}/sources?limit=200`),
  });

export const useAdmitSource = (projectId: string) => {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: SourceAdmitIn) => apiPost<Admission>(`/api/v1/projects/${id(projectId)}/sources`, body),
    onSuccess: () => client.invalidateQueries({ queryKey: ["sources", projectId] }),
  });
};

export const useSource = (sourceId: string) =>
  useQuery({ queryKey: ["source", sourceId], queryFn: () => apiGet<SourceDetail>(`/api/v1/sources/${id(sourceId)}`) });

export const useSnapshots = (sourceId: string) =>
  useQuery({
    queryKey: ["snapshots", sourceId],
    queryFn: () => apiGet<SnapshotList>(`/api/v1/sources/${id(sourceId)}/snapshots?limit=200`),
  });

export const useCaptureSnapshot = (sourceId: string) => {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: SnapshotCaptureIn) => apiPost<Snapshot>(`/api/v1/sources/${id(sourceId)}/snapshots`, body),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["snapshots", sourceId] });
      void client.invalidateQueries({ queryKey: ["source", sourceId] });
    },
  });
};

export const useSnapshotIntegrity = (snapshotId: string | null) =>
  useQuery({
    queryKey: ["snapshot-integrity", snapshotId],
    queryFn: () => apiGet<Integrity>(`/api/v1/snapshots/${id(snapshotId ?? "")}/integrity`),
    enabled: snapshotId !== null,
  });

export const useSnapshotContent = (snapshotId: string | null) =>
  useQuery({
    queryKey: ["snapshot-content", snapshotId],
    queryFn: () => apiGet<SnapshotContent>(`/api/v1/snapshots/${id(snapshotId ?? "")}/content`),
    enabled: snapshotId !== null,
    retry: false,
  });
