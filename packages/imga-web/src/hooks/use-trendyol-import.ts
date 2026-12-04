import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { usePathname, useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";

import { ApiError, apiRequest } from "@/lib/api-client";
import { useAuthStore } from "@/lib/auth-store";

const base = "/tenants/me/analyze/trendyol-import";

export type TrendyolKind = "questions" | "claims";
export type TrendyolStatus = "queued" | "fetching" | "delivering" | "done" | "empty" | "failed";

export interface TrendyolConnection {
  connected: boolean;
  seller_id: string | null;
  display_name: string | null;
  sync_interval_minutes: number | null;
  last_sync_at: string | null;
  last_success_at: string | null;
  last_error: string | null;
}

export interface TrendyolConnectionInput {
  seller_id: string;
  api_key: string;
  api_secret: string;
  sync_interval_minutes?: number | null;
}

export interface TrendyolImportInput {
  kinds?: TrendyolKind[];
  lookback_days?: number;
  auto_create_tickets?: boolean;
}

export interface TrendyolEnqueued {
  job_id: string;
}

export interface TrendyolJob {
  status: TrendyolStatus;
  stage: TrendyolStatus;
  fetched: { questions: number; claims: number };
  new_count: number;
  skipped_existing_count: number;
  batch_job_id: string | null;
  error_code: string | null;
  partial: boolean;
  stats?: {
    truncated?: boolean;
    errors?: Partial<Record<TrendyolKind, string>>;
  };
}

export interface TrendyolRun extends TrendyolJob {
  job_id: string;
  trigger: "manual" | "schedule";
  started_at: string;
  finished_at: string | null;
}

const providerErrorCodes = [
  "trendyol_auth_failed",
  "trendyol_forbidden",
  "trendyol_rate_limited",
  "trendyol_unavailable",
  "trendyol_bad_file",
] as const;
const requestErrorCodes = [
  ...providerErrorCodes,
  "invalid_request",
  "connection_not_found",
  "run_not_found",
  "sync_busy",
] as const;
const runErrorCodes = [
  ...providerErrorCodes,
  "no_new_records",
  "connection_removed",
  "credential_changed",
  "sync_failed",
  "batch_missing",
  "batch_not_completed",
] as const;

export function trendyolErrorCode(error: unknown) {
  if (error instanceof ApiError) {
    const body = error.body;
    const code = typeof body === "object" && body !== null && "code" in body ? body.code : null;
    return requestErrorCodes.find((known) => known === code) ?? null;
  }
  return runErrorCodes.find((known) => known === error) ?? null;
}

export function isTrendyolTerminal(status: TrendyolStatus) {
  return status === "done" || status === "empty" || status === "failed";
}

export function isPermanentTrendyolJobError(error: unknown) {
  return (
    error instanceof ApiError &&
    error.status >= 400 &&
    error.status < 500 &&
    ![408, 425, 429].includes(error.status)
  );
}

export const trendyolKeys = {
  connection: (tenant: string | null) => ["trendyol-import", tenant, "connection"] as const,
  runs: (tenant: string | null) => ["trendyol-import", tenant, "runs"] as const,
  job: (tenant: string | null, jobId: string | null) =>
    ["trendyol-import", tenant, "job", jobId] as const,
};

function currentTenant(state: ReturnType<typeof useAuthStore.getState>) {
  return state.activeContext?.tenant_id ?? null;
}

function useTenantId() {
  return useAuthStore(currentTenant);
}

const scopedParams = ["job", "days", "kinds"] as const;

function hasImportParams(params: Pick<URLSearchParams, "has">) {
  return scopedParams.some((name) => params.has(name));
}

export function useTrendyolPageScope() {
  const tenantId = useTenantId();
  const pathname = usePathname();
  const params = useSearchParams();
  // On remount, Next may still expose the outgoing tenant's URL for one render.
  const [resetting, setResetting] = useState(
    () =>
      typeof window !== "undefined" &&
      hasImportParams(params) &&
      !hasImportParams(new URLSearchParams(window.location.search)),
  );
  if (resetting && !hasImportParams(params)) setResetting(false);

  // AppShell remounts the page when the active tenant changes. Clear the outgoing
  // run's URL during the store notification, before the new page reads its first job.
  useEffect(
    () =>
      useAuthStore.subscribe((next, previous) => {
        if (!currentTenant(previous) || currentTenant(previous) === currentTenant(next)) return;
        const url = new URL(window.location.href);
        if (url.pathname !== pathname || !hasImportParams(url.searchParams)) return;
        for (const name of scopedParams) url.searchParams.delete(name);
        window.history.replaceState(null, "", url);
      }),
    [pathname],
  );

  return { tenantId, resetting };
}

async function requestForTenant<T>(
  tenant: string | null,
  path: string,
  options?: Parameters<typeof apiRequest>[1],
) {
  if (!tenant || currentTenant(useAuthStore.getState()) !== tenant) {
    throw new Error("Trendyol request belongs to an inactive tenant");
  }
  // apiRequest can replay a 401 after refreshing the session cookie.
  // Keep the same cancellation signal on the original request and its replay.
  const controller = new AbortController();
  const abort = () => controller.abort();
  const signal = options?.signal;
  if (signal?.aborted) abort();
  signal?.addEventListener("abort", abort, { once: true });
  const unsubscribe = useAuthStore.subscribe((state) => {
    if (currentTenant(state) !== tenant) abort();
  });
  try {
    return await apiRequest<T>(path, { ...options, signal: controller.signal });
  } finally {
    unsubscribe();
    signal?.removeEventListener("abort", abort);
  }
}

export function useTrendyolConnection() {
  const tenant = useTenantId();
  return useQuery({
    queryKey: trendyolKeys.connection(tenant),
    enabled: !!tenant,
    queryFn: ({ signal }) =>
      requestForTenant<TrendyolConnection>(tenant, `${base}/connection`, { signal }),
  });
}

export function useTrendyolRuns() {
  const tenant = useTenantId();
  return useQuery({
    queryKey: trendyolKeys.runs(tenant),
    enabled: !!tenant,
    queryFn: ({ signal }) =>
      requestForTenant<TrendyolRun[]>(tenant, `${base}/runs?limit=20`, { signal }),
  });
}

export function useTrendyolJob(jobId: string | null) {
  const tenant = useTenantId();
  return useQuery({
    queryKey: trendyolKeys.job(tenant, jobId),
    enabled: !!tenant && !!jobId,
    queryFn: ({ signal }) => {
      if (!jobId) throw new Error("Missing job ID");
      return requestForTenant<TrendyolJob>(tenant, `${base}/jobs/${encodeURIComponent(jobId)}`, {
        signal,
      });
    },
    // Polling also retries transient errors, at the same two-second cadence.
    retry: false,
    refetchInterval: ({ state: { data, error } }) => {
      if (isPermanentTrendyolJobError(error)) return false;
      return data && isTrendyolTerminal(data.status) ? false : 2_000;
    },
  });
}

export function useSaveTrendyolConnection() {
  const tenant = useTenantId();
  const client = useQueryClient();
  return useMutation({
    gcTime: 0,
    networkMode: "always",
    mutationFn: async (input: TrendyolConnectionInput) => {
      const minutes = input.sync_interval_minutes;
      if (minutes != null && (!Number.isInteger(minutes) || minutes < 60 || minutes > 10_080)) {
        throw new ApiError(422, "Invalid sync interval", { code: "invalid_request" });
      }
      return requestForTenant<TrendyolConnection>(tenant, `${base}/connection`, {
        method: "PUT",
        body: input,
      });
    },
    onSuccess: (connection) => {
      client.setQueryData(trendyolKeys.connection(tenant), connection);
      void client.invalidateQueries({ queryKey: trendyolKeys.runs(tenant) });
    },
  });
}

export function useDeleteTrendyolConnection() {
  const tenant = useTenantId();
  const client = useQueryClient();
  return useMutation({
    networkMode: "always",
    mutationFn: () => requestForTenant<void>(tenant, `${base}/connection`, { method: "DELETE" }),
    onSuccess: () =>
      Promise.all([
        client.invalidateQueries({ queryKey: trendyolKeys.connection(tenant) }),
        client.invalidateQueries({ queryKey: trendyolKeys.runs(tenant) }),
      ]),
  });
}

export function useStartTrendyolImport() {
  const tenant = useTenantId();
  const client = useQueryClient();
  return useMutation({
    networkMode: "always",
    mutationFn: (input: TrendyolImportInput) =>
      requestForTenant<TrendyolEnqueued>(tenant, base, { method: "POST", body: input }),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: trendyolKeys.runs(tenant) });
    },
  });
}

export function useUploadTrendyolReviews() {
  const tenant = useTenantId();
  const client = useQueryClient();
  return useMutation({
    networkMode: "always",
    mutationFn: (file: File) => {
      const body = new FormData();
      body.append("file", file);
      return requestForTenant<TrendyolEnqueued>(tenant, `${base}/reviews-file`, {
        method: "POST",
        body,
      });
    },
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: trendyolKeys.runs(tenant) });
    },
  });
}
