import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import {
  apiGet,
  apiPost,
  type Dashboard,
  type Diagnostics,
  type Health,
  type Job,
  type JobDetail,
  type JobStatus,
  type LogLine,
  type LogPage,
  type Worker,
} from "./client";

export const ACTIVE_STATUSES: JobStatus[] = ["queued", "running", "interrupted"];
export const isActive = (status: JobStatus) => ACTIVE_STATUSES.includes(status);

export const useHealth = () =>
  useQuery({ queryKey: ["health"], queryFn: () => apiGet<Health>("/api/v1/health"), refetchInterval: 10_000 });

export const useWorker = () =>
  useQuery({ queryKey: ["worker"], queryFn: () => apiGet<Worker>("/api/v1/worker"), refetchInterval: 5_000 });

export const useDiagnostics = () =>
  useQuery({ queryKey: ["diagnostics"], queryFn: () => apiGet<Diagnostics>("/api/v1/diagnostics") });

export const useDashboard = () =>
  useQuery({ queryKey: ["dashboard"], queryFn: () => apiGet<Dashboard>("/api/v1/dashboard"), refetchInterval: 3_000 });

export const useJob = (jobId: string) =>
  useQuery({
    queryKey: ["job", jobId],
    queryFn: () => apiGet<JobDetail>(`/api/v1/jobs/${encodeURIComponent(jobId)}`),
    refetchInterval: (query) => (query.state.data && !isActive(query.state.data.status) ? false : 2_000),
  });

/** Polls new log lines with the server's ``after`` cursor while ``active`` (plus once after it ends). */
export function useJobLogs(jobId: string, active: boolean, intervalMs = 2_000) {
  const [lines, setLines] = useState<LogLine[]>([]);
  const [error, setError] = useState<string | null>(null);
  const cursor = useRef(0);

  useEffect(() => {
    cursor.current = 0;
    setLines([]);
  }, [jobId]);

  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const poll = async () => {
      try {
        const page = await apiGet<LogPage>(
          `/api/v1/jobs/${encodeURIComponent(jobId)}/logs?after=${cursor.current}`,
        );
        if (cancelled) return;
        cursor.current = page.next_after;
        if (page.logs.length > 0) setLines((previous) => [...previous, ...page.logs]);
        setError(null);
      } catch (exc) {
        if (!cancelled) setError(exc instanceof Error ? exc.message : "logs unavailable");
      }
      if (!cancelled && active) timer = setTimeout(poll, intervalMs);
    };
    void poll();
    return () => {
      cancelled = true;
      if (timer !== undefined) clearTimeout(timer);
    };
  }, [jobId, active, intervalMs]);

  return { lines, error };
}

function useJobMutation(action: (jobId: string) => Promise<Job>) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: action,
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: ["job"] });
      void client.invalidateQueries({ queryKey: ["dashboard"] });
    },
  });
}

export const useStartJob = () => {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: { type: string; payload?: Record<string, unknown> }) => apiPost<Job>("/api/v1/jobs", body),
    onSuccess: () => void client.invalidateQueries({ queryKey: ["dashboard"] }),
  });
};

export const useCancelJob = () =>
  useJobMutation((jobId) => apiPost<Job>(`/api/v1/jobs/${encodeURIComponent(jobId)}/cancel`));

export const useRetryJob = () =>
  useJobMutation((jobId) => apiPost<Job>(`/api/v1/jobs/${encodeURIComponent(jobId)}/retry`));
