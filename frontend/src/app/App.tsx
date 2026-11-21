import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useState } from "react";
import { BrowserRouter, Route, Routes } from "react-router";
import { DashboardPage } from "../pages/DashboardPage";
import { JobDetailPage } from "../pages/JobDetailPage";
import { PlannedPage } from "../pages/PlannedPage";
import { ProjectSourcesPage, ResearchPage, SourceDetailPage } from "../pages/research/ResearchPage";
import { AiSection } from "../pages/ai/AiSection";
import { ModelsPage } from "../pages/ai/ModelsPage";
import { ProvidersPage } from "../pages/ai/ProvidersPage";
import { UsagePage } from "../pages/ai/UsagePage";
import { SettingsPage } from "../pages/SettingsPage";
import { Layout } from "./Layout";
import { MODULES } from "./modules";

const BUILT = new Set(["/", "/settings", "/providers", "/research"]);
const PLANNED = MODULES.filter((module) => !BUILT.has(module.path));

export function AppRoutes() {
  return (
    <Routes>
      <Route element={<Layout />}>
        <Route index element={<DashboardPage />} />
        <Route path="settings" element={<SettingsPage />} />
        <Route path="jobs/:jobId" element={<JobDetailPage />} />
        <Route path="research" element={<ResearchPage />} />
        <Route path="research/projects/:projectId" element={<ProjectSourcesPage />} />
        <Route path="research/sources/:sourceId" element={<SourceDetailPage />} />
        <Route path="providers" element={<AiSection />}>
          <Route index element={<ProvidersPage />} />
          <Route path="models" element={<ModelsPage />} />
          <Route path="usage" element={<UsagePage />} />
        </Route>
        {PLANNED.map((module) => (
          <Route
            key={module.path}
            path={module.path.slice(1)}
            element={<PlannedPage title={module.label} milestone={module.milestone} />}
          />
        ))}
        <Route path="*" element={<PlannedPage title="Page not found" />} />
      </Route>
    </Routes>
  );
}

export function App({ client }: { client?: QueryClient }) {
  const [queryClient] = useState(() => client ?? new QueryClient());
  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <AppRoutes />
      </BrowserRouter>
    </QueryClientProvider>
  );
}
