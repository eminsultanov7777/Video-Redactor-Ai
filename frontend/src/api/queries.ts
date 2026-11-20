import { useQuery } from "@tanstack/react-query";
import { apiGet, type Diagnostics, type Health, type Worker } from "./client";

export const useHealth = () =>
  useQuery({ queryKey: ["health"], queryFn: () => apiGet<Health>("/api/v1/health"), refetchInterval: 10_000 });

export const useWorker = () =>
  useQuery({ queryKey: ["worker"], queryFn: () => apiGet<Worker>("/api/v1/worker"), refetchInterval: 5_000 });

export const useDiagnostics = () =>
  useQuery({ queryKey: ["diagnostics"], queryFn: () => apiGet<Diagnostics>("/api/v1/diagnostics") });
