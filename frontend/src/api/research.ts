import type { components } from "./schema";
import { apiGet, apiPost } from "./client";

/** Types below come from the backend-generated OpenAPI schema on feature/m3-0-b-backend. */
export type Source = components["schemas"]["SourceOut"];
export type SourceDetail = components["schemas"]["SourceDetailOut"];
export type SourceList = components["schemas"]["SourceListOut"];
export type SourceKind = Source["kind"];
export type SourceCategory = Source["source_category"];
export type RightsStatus = Source["rights_status"];
export type SourceStatus = Source["status"];
export type Snapshot = components["schemas"]["SnapshotOut"];
export type SnapshotInput = components["schemas"]["SnapshotIn"];
export type SnapshotCaptureInput = components["schemas"]["SnapshotCaptureIn"];
export type SnapshotList = components["schemas"]["SnapshotListOut"];
export type Integrity = components["schemas"]["IntegrityOut"];
export type IntegrityStatus = Integrity["status"];
export type Admission = components["schemas"]["AdmissionOut"];
export type SourceAdmissionInput = components["schemas"]["SourceAdmitIn"];
export type Evidence = components["schemas"]["EvidenceOut"];
export type ClaimInput = components["schemas"]["ClaimIn"];
export type Claim = components["schemas"]["ClaimOut"];
export type Review = components["schemas"]["ReviewOut"];
export type ReviewState = Review["state"];
export type Approval = components["schemas"]["ApprovalOut"];
export type PackageVersionSummary = components["schemas"]["PackageVersionSummaryOut"];
export type PackageVersion = components["schemas"]["PackageVersionOut"];
export type ResearchPackage = components["schemas"]["PackageOut"];
export type ResearchPackageDetail = components["schemas"]["PackageDetailOut"];
export type PackageList = components["schemas"]["PackageListOut"];
export type ContentPlan = components["schemas"]["PlanOut"];
export type ContentPlanDetail = components["schemas"]["PlanDetailOut"];
export type PlanList = components["schemas"]["PlanListOut"];
export type PlanVersion = components["schemas"]["PlanVersionOut"];
export type PackageVersionInput = components["schemas"]["PackageVersionIn"];
export type PlanVersionInput = components["schemas"]["PlanVersionIn"];

const p = "/api/v1";
export const researchApi = {
  sources: (projectId: string, status: SourceStatus | "all" = "active") => {
    const params = new URLSearchParams({ limit: "100" });
    if (status !== "all") params.set("status", status);
    return apiGet<SourceList>(`${p}/projects/${encodeURIComponent(projectId)}/sources?${params.toString()}`);
  },
  source: (id: string) => apiGet<SourceDetail>(`${p}/sources/${encodeURIComponent(id)}`),
  admit: (projectId: string, body: SourceAdmissionInput) => apiPost<Admission>(`${p}/projects/${encodeURIComponent(projectId)}/sources`, body),
  archiveSource: (id: string, expected_version: number) => apiPost<SourceDetail>(`${p}/sources/${encodeURIComponent(id)}/archive`, { expected_version }),
  unarchiveSource: (id: string, expected_version: number) => apiPost<SourceDetail>(`${p}/sources/${encodeURIComponent(id)}/unarchive`, { expected_version }),
  addSnapshot: (id: string, body: SnapshotCaptureInput) => apiPost<Snapshot>(`${p}/sources/${encodeURIComponent(id)}/snapshots`, body),
  snapshots: (id: string) => apiGet<SnapshotList>(`${p}/sources/${encodeURIComponent(id)}/snapshots?limit=100`),
  integrity: (id: string) => apiGet<Integrity>(`${p}/snapshots/${encodeURIComponent(id)}/integrity`),
  snapshotContent: (id: string) => apiGet<components["schemas"]["SnapshotContentOut"]>(`${p}/snapshots/${encodeURIComponent(id)}/content`),
  packages: (projectId: string) => apiGet<PackageList>(`${p}/projects/${encodeURIComponent(projectId)}/research-packages?limit=100`),
  package: (id: string) => apiGet<ResearchPackageDetail>(`${p}/research-packages/${encodeURIComponent(id)}`),
  packageVersions: (id: string) => apiGet<components["schemas"]["PackageVersionListOut"]>(`${p}/research-packages/${encodeURIComponent(id)}/versions?limit=100`),
  packageVersion: (id: string) => apiGet<PackageVersion>(`${p}/research-package-versions/${encodeURIComponent(id)}`),
  createPackage: (projectId: string, title: string) => apiPost<ResearchPackage>(`${p}/projects/${encodeURIComponent(projectId)}/research-packages`, { title }),
  createPackageVersion: (id: string, body: PackageVersionInput) => apiPost<PackageVersion>(`${p}/research-packages/${encodeURIComponent(id)}/versions`, body),
  reviewPackageVersion: (id: string, decision: "approve" | "reject", expected_sha256: string, note: string | null) => apiPost<PackageVersion>(`${p}/research-package-versions/${encodeURIComponent(id)}/${decision}`, { expected_sha256, note }),
  plans: (projectId: string) => apiGet<PlanList>(`${p}/projects/${encodeURIComponent(projectId)}/content-plans?limit=100`),
  plan: (id: string) => apiGet<ContentPlanDetail>(`${p}/content-plans/${encodeURIComponent(id)}`),
  createPlan: (projectId: string, title: string) => apiPost<ContentPlan>(`${p}/projects/${encodeURIComponent(projectId)}/content-plans`, { title }),
  createPlanVersion: (id: string, body: PlanVersionInput) => apiPost<PlanVersion>(`${p}/content-plans/${encodeURIComponent(id)}/versions`, body),
  planVersions: (id: string) => apiGet<components["schemas"]["PlanVersionListOut"]>(`${p}/content-plans/${encodeURIComponent(id)}/versions?limit=100`),
  planVersion: (id: string) => apiGet<PlanVersion>(`${p}/content-plan-versions/${encodeURIComponent(id)}`),
  reviewPlanVersion: (id: string, decision: "approve" | "reject", expected_sha256: string, note: string | null) => apiPost<PlanVersion>(`${p}/content-plan-versions/${encodeURIComponent(id)}/${decision}`, { expected_sha256, note }),
};
