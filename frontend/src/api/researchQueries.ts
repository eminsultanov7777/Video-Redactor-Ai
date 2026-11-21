import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { researchApi, type PackageVersionInput, type PlanVersionInput, type SourceAdmissionInput } from "./research";

export const useSources = (projectId: string, status: "active" | "archived" | "all" = "active") => useQuery({ queryKey: ["sources", projectId, status], queryFn: () => researchApi.sources(projectId, status), enabled: Boolean(projectId) });
export const useSource = (id: string) => useQuery({ queryKey: ["source", id], queryFn: () => researchApi.source(id), enabled: Boolean(id) });
export const useSnapshots = (id: string) => useQuery({ queryKey: ["snapshots", id], queryFn: () => researchApi.snapshots(id), enabled: Boolean(id) });
export const useSnapshotIntegrity = (id: string, enabled = true) => useQuery({ queryKey: ["snapshot-integrity", id], queryFn: () => researchApi.integrity(id), enabled: Boolean(id) && enabled });
export const useSnapshotContent = (id: string, enabled: boolean) => useQuery({ queryKey: ["snapshot-content", id], queryFn: () => researchApi.snapshotContent(id), enabled: Boolean(id) && enabled });
export const usePackages = (projectId: string) => useQuery({ queryKey: ["research-packages", projectId], queryFn: () => researchApi.packages(projectId), enabled: Boolean(projectId) });
export const usePackage = (id: string) => useQuery({ queryKey: ["research-package", id], queryFn: () => researchApi.package(id), enabled: Boolean(id) });
export const usePackageVersions = (id: string) => useQuery({ queryKey: ["package-versions", id], queryFn: () => researchApi.packageVersions(id), enabled: Boolean(id) });
export const usePackageVersion = (id: string) => useQuery({ queryKey: ["package-version", id], queryFn: () => researchApi.packageVersion(id), enabled: Boolean(id) });
export const usePlans = (projectId: string) => useQuery({ queryKey: ["content-plans", projectId], queryFn: () => researchApi.plans(projectId), enabled: Boolean(projectId) });
export const usePlan = (id: string) => useQuery({ queryKey: ["content-plan", id], queryFn: () => researchApi.plan(id), enabled: Boolean(id) });
export const usePlanVersions = (id: string) => useQuery({ queryKey: ["plan-versions", id], queryFn: () => researchApi.planVersions(id), enabled: Boolean(id) });
export const usePlanVersion = (id: string) => useQuery({ queryKey: ["plan-version", id], queryFn: () => researchApi.planVersion(id), enabled: Boolean(id) });

function useInvalidateProjectData(projectId: string) {
  const client = useQueryClient();
  return () => {
    void client.invalidateQueries({ queryKey: ["sources", projectId] });
    void client.invalidateQueries({ queryKey: ["research-packages", projectId] });
    void client.invalidateQueries({ queryKey: ["content-plans", projectId] });
  };
}

export const useAdmitSource = (projectId: string) => {
  const invalidate = useInvalidateProjectData(projectId);
  return useMutation({ mutationFn: (body: SourceAdmissionInput) => researchApi.admit(projectId, body), onSuccess: invalidate });
};
export const useSourceStatusAction = (projectId: string) => {
  const invalidate = useInvalidateProjectData(projectId);
  return useMutation({ mutationFn: ({ id, version, action }: { id: string; version: number; action: "archive" | "unarchive" }) => action === "archive" ? researchApi.archiveSource(id, version) : researchApi.unarchiveSource(id, version), onSuccess: invalidate });
};
export const useAddSnapshot = (projectId: string, sourceId: string) => {
  const invalidate = useInvalidateProjectData(projectId);
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: Parameters<typeof researchApi.addSnapshot>[1]) => researchApi.addSnapshot(sourceId, body),
    onSuccess: () => {
      invalidate();
      void client.invalidateQueries({ queryKey: ["source", sourceId] });
      void client.invalidateQueries({ queryKey: ["snapshots", sourceId] });
      void client.invalidateQueries({ queryKey: ["research-packages"] });
      void client.invalidateQueries({ queryKey: ["content-plans"] });
      void client.invalidateQueries({ queryKey: ["package-versions"] });
    },
  });
};
export const useCreatePackage = (projectId: string) => {
  const invalidate = useInvalidateProjectData(projectId);
  return useMutation({ mutationFn: (title: string) => researchApi.createPackage(projectId, title), onSuccess: invalidate });
};
export const useCreatePackageVersion = (projectId: string, packageId: string) => {
  const invalidate = useInvalidateProjectData(projectId);
  const client = useQueryClient();
  return useMutation({ mutationFn: (body: PackageVersionInput) => researchApi.createPackageVersion(packageId, body), onSuccess: () => { invalidate(); void client.invalidateQueries({ queryKey: ["package-versions", packageId] }); void client.invalidateQueries({ queryKey: ["research-package", packageId] }); } });
};
export const useReviewPackageVersion = (projectId: string) => {
  const invalidate = useInvalidateProjectData(projectId);
  const client = useQueryClient();
  return useMutation({ mutationFn: ({ versionId, decision, sha, note }: { versionId: string; decision: "approve" | "reject"; sha: string; note: string | null }) => researchApi.reviewPackageVersion(versionId, decision, sha, note), onSuccess: (_data, variables) => { invalidate(); void client.invalidateQueries({ queryKey: ["package-version", variables.versionId] }); void client.invalidateQueries({ queryKey: ["package-versions"] }); } });
};
export const useCreatePlan = (projectId: string) => {
  const invalidate = useInvalidateProjectData(projectId);
  return useMutation({ mutationFn: (title: string) => researchApi.createPlan(projectId, title), onSuccess: invalidate });
};
export const useCreatePlanVersion = (projectId: string, planId: string) => {
  const invalidate = useInvalidateProjectData(projectId);
  const client = useQueryClient();
  return useMutation({ mutationFn: (body: PlanVersionInput) => researchApi.createPlanVersion(planId, body), onSuccess: () => { invalidate(); void client.invalidateQueries({ queryKey: ["content-plan", planId] }); } });
};
export const useReviewPlanVersion = (projectId: string) => {
  const invalidate = useInvalidateProjectData(projectId);
  const client = useQueryClient();
  return useMutation({ mutationFn: ({ versionId, decision, sha, note }: { versionId: string; decision: "approve" | "reject"; sha: string; note: string | null }) => researchApi.reviewPlanVersion(versionId, decision, sha, note), onSuccess: (_data, variables) => { invalidate(); void client.invalidateQueries({ queryKey: ["content-plan"] }); void client.invalidateQueries({ queryKey: ["plan-version", variables.versionId] }); } });
};
