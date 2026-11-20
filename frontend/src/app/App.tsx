import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { useState } from "react";
import { BrowserRouter, Route, Routes } from "react-router";
import { DashboardPage } from "../pages/DashboardPage";
import { JobDetailPage } from "../pages/JobDetailPage";
import { PlannedPage } from "../pages/PlannedPage";
import { SettingsPage } from "../pages/SettingsPage";
import { Layout } from "./Layout";
import { MODULES } from "./modules";

const PLANNED = MODULES.filter((module) => module.path !== "/" && module.path !== "/settings");

export function AppRoutes() {
  return (
    <Routes>
      <Route element={<Layout />}>
        <Route index element={<DashboardPage />} />
        <Route path="settings" element={<SettingsPage />} />
        <Route path="jobs/:jobId" element={<JobDetailPage />} />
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
