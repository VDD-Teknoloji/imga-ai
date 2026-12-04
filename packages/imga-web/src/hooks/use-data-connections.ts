"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { ApiError, apiRequest } from "@/lib/api-client";

export type DataConnectionKind = "messai" | "asakai";
export type DataConnectionStatus = "active" | "paused" | "error";

export interface DataConnectionRun {
  job_id: string;
  status: string;
  new_count: number;
  skipped_existing_count: number;
  started_at: string | null;
  finished_at: string | null;
}

export interface DataConnection {
  id: string;
  kind: DataConnectionKind;
  external_account_id: string;
  streams: string[];
  status: DataConnectionStatus;
  sync_interval_minutes: number | null;
  last_sync_at: string | null;
  last_success_at: string | null;
  last_error: string | null;
  last_run: DataConnectionRun | null;
}

export interface CreateDataConnectionInput {
  kind: DataConnectionKind;
  external_account_id: string;
  streams?: string[];
  sync_interval_minutes?: number | null;
  backfill_days?: number;
}

export interface UpdateDataConnectionInput {
  sync_interval_minutes?: number | null;
  status?: "active" | "paused";
  streams?: string[];
}

interface Items<T> {
  items: T[];
}

const errorCodes = [
  "source_not_configured",
  "source_unavailable",
  "source_tenant_not_found",
  "source_account_conflict",
  "no_new_records",
  "sync_busy",
  "connection_exists",
  "connection_not_found",
  "connection_paused",
  "connection_removed",
  "invalid_account",
  "invalid_streams",
  "invalid_request",
  "tenant_deleted",
] as const;

// The API returns bare arrays for list endpoints; the cache keeps the { items } shape.
function toItems<T>(value: Items<T> | T[]): Items<T> {
  return Array.isArray(value) ? { items: value } : value;
}

export function dataConnectionErrorCode(error: unknown) {
  const value = error instanceof ApiError ? error.body : error;
  const code = typeof value === "object" && value !== null && "code" in value ? value.code : value;
  return errorCodes.find((known) => known === code) ?? null;
}

export const dataConnectionKeys = {
  list: (tenantId: string) => ["admin-data-connections", tenantId, "list"] as const,
  runs: (tenantId: string, id: string) => ["admin-data-connections", tenantId, "runs", id] as const,
};

function listPath(tenantId: string) {
  if (!tenantId) throw new Error("Missing tenant ID");
  return `/admin/tenants/${encodeURIComponent(tenantId)}/data-connections`;
}

function connectionPath(tenantId: string, id: string) {
  if (!id) throw new Error("Missing connection ID");
  return `${listPath(tenantId)}/${encodeURIComponent(id)}`;
}

const pollInterval = 3_000;

export function useDataConnections(tenantId: string) {
  return useQuery({
    queryKey: dataConnectionKeys.list(tenantId),
    enabled: Boolean(tenantId),
    queryFn: async ({ signal }) =>
      toItems(await apiRequest<Items<DataConnection> | DataConnection[]>(listPath(tenantId), { signal })),
    refetchInterval: ({ state: { data, error } }) =>
      !error && data?.items.some(({ last_run }) => last_run?.finished_at === null)
        ? pollInterval
        : false,
  });
}

export function useDataConnectionRuns(
  tenantId: string,
  id: string,
  expectedJobId?: string,
  submittedAt = 0,
) {
  const client = useQueryClient();
  return useQuery({
    queryKey: dataConnectionKeys.runs(tenantId, id),
    enabled: Boolean(tenantId && id),
    queryFn: async ({ signal }) => {
      const result = toItems(
        await apiRequest<Items<DataConnectionRun> | DataConnectionRun[]>(
        `${connectionPath(tenantId, id)}/runs?limit=20`,
        { signal },
      ),
      );
      // A 202 can arrive before the new job is visible in the connection summary.
      const latest = result.items[0];
      if (latest && latest.job_id === expectedJobId) {
        const listKey = dataConnectionKeys.list(tenantId);
        const list = client.getQueryData<Items<DataConnection>>(listKey);
        const previous = list?.items.find((connection) => connection.id === id)?.last_run;
        if (previous?.job_id !== latest.job_id || previous.finished_at !== latest.finished_at) {
          void client.invalidateQueries({ queryKey: listKey });
        }
      }
      return result;
    },
    refetchInterval: ({ state: { data, error } }) => {
      if (error) return false;
      if (data?.items.some((run) => run.finished_at === null)) return pollInterval;
      const awaitingJob = expectedJobId && !data?.items.some((run) => run.job_id === expectedJobId);
      return awaitingJob && Date.now() - submittedAt < 60_000 ? pollInterval : false;
    },
  });
}

export function useCreateDataConnection(tenantId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationKey: ["admin-data-connections", tenantId, "create"],
    mutationFn: (body: CreateDataConnectionInput) =>
      apiRequest<DataConnection>(listPath(tenantId), { method: "POST", body }),
    onSuccess: () => client.invalidateQueries({ queryKey: dataConnectionKeys.list(tenantId) }),
  });
}

export function useUpdateDataConnection(tenantId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationKey: ["admin-data-connections", tenantId, "update"],
    mutationFn: ({ id, body }: { id: string; body: UpdateDataConnectionInput }) =>
      apiRequest<DataConnection>(connectionPath(tenantId, id), { method: "PATCH", body }),
    onSuccess: () => client.invalidateQueries({ queryKey: dataConnectionKeys.list(tenantId) }),
  });
}

export function useSyncDataConnection(tenantId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationKey: ["admin-data-connections", tenantId, "sync"],
    mutationFn: (id: string) =>
      apiRequest<{ job_id: string }>(`${connectionPath(tenantId, id)}/sync`, { method: "POST" }),
    onSuccess: (_job, id) =>
      Promise.all([
        client.invalidateQueries({ queryKey: dataConnectionKeys.list(tenantId) }),
        client.invalidateQueries({ queryKey: dataConnectionKeys.runs(tenantId, id) }),
      ]),
  });
}

export function useDeleteDataConnection(tenantId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationKey: ["admin-data-connections", tenantId, "delete"],
    mutationFn: (id: string) => apiRequest<void>(connectionPath(tenantId, id), { method: "DELETE" }),
    // DELETE pauses this connection and preserves its run history.
    onSuccess: () => client.invalidateQueries({ queryKey: dataConnectionKeys.list(tenantId) }),
  });
}
