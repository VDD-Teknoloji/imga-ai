"use client";

import { type QueryClient, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { ApiError, apiRequest } from "@/lib/api-client";

export interface XBackfillRun {
  job_id: string;
  status: "queued" | "running" | "completed" | "failed";
  checked: number;
  resolved: number;
  unresolved: number;
  not_found: number;
  unavailable: number;
  failed: number;
  updated_at: string;
}

function tenantPath(tenantId: string) {
  if (!tenantId) throw new Error("Missing tenant ID");
  return `/admin/tenants/${encodeURIComponent(tenantId)}`;
}

export const xBackfillKey = (tenantId: string) => ["admin-x-backfill", tenantId] as const;

export function isBackfillActive(run?: XBackfillRun | null) {
  return run?.status === "queued" || run?.status === "running";
}

function invalidateXReviews(client: QueryClient, tenantId: string) {
  for (const key of ["reviews", "reviews-summary", "review-detail"]) {
    void client.invalidateQueries({ queryKey: [key] });
  }
  void client.invalidateQueries({ queryKey: ["intelligence", tenantId] });
}

export function useXBackfill(tenantId: string) {
  const client = useQueryClient();
  const queryKey = xBackfillKey(tenantId);
  const path = `${tenantPath(tenantId)}/x-authors/backfill`;
  const latest = useQuery({
    queryKey,
    queryFn: async ({ signal }) => {
      const run = await apiRequest<XBackfillRun | null>(path, { signal });
      const previous = client.getQueryData<XBackfillRun | null>(queryKey);
      if (
        run &&
        !isBackfillActive(run) &&
        (run.resolved > 0 || run.unresolved > 0) &&
        (previous?.job_id !== run.job_id || previous.status !== run.status)
      ) {
        invalidateXReviews(client, tenantId);
        void client.invalidateQueries({ queryKey: ["admin-x-author", tenantId] });
      }
      return run;
    },
    refetchInterval: ({ state }) => (isBackfillActive(state.data) ? 3000 : false),
  });
  const start = useMutation({
    mutationFn: (retryUnresolved: boolean) =>
      apiRequest<XBackfillRun>(retryUnresolved ? `${path}?retry_unresolved=true` : path, {
        method: "POST",
      }),
    onSuccess: async (run) => {
      await client.cancelQueries({ queryKey });
      client.setQueryData(queryKey, run);
    },
    onError: () => client.invalidateQueries({ queryKey }),
  });
  return { latest, start };
}

export interface XAuthorPreview {
  count: number;
  customer_account_exists: boolean;
  items: Array<{
    id: string;
    date: string;
    text: string;
    source_url: string | null;
    has_ticket: boolean;
  }>;
}

export function normalizeXHandle(value: string | null) {
  const handle = value?.trim().replace(/^@/, "") ?? "";
  return /^[A-Za-z0-9_]{1,64}$/.test(handle) ? handle : "";
}

export function currentAuthorCount(error: unknown) {
  if (!(error instanceof ApiError) || error.status !== 409) return null;
  const body = error.body;
  const detail = body && typeof body === "object" && "detail" in body ? body.detail : null;
  return detail &&
    typeof detail === "object" &&
    "current_count" in detail &&
    typeof detail.current_count === "number"
    ? detail.current_count
    : null;
}

export const xAuthorKey = (tenantId: string, handle: string) =>
  ["admin-x-author", tenantId, handle.toLowerCase()] as const;

export type AuthorAction = { action: "hide"; count: number } | { action: "restore" };

export function useXAuthorReviews(tenantId: string, handle: string) {
  const client = useQueryClient();
  const path = `${tenantPath(tenantId)}/reviews`;
  const queryKey = xAuthorKey(tenantId, handle);
  const preview = useQuery({
    queryKey,
    queryFn: ({ signal }) =>
      apiRequest<XAuthorPreview>(`${path}/by-author?handle=${encodeURIComponent(handle)}`, {
        signal,
      }),
    enabled: Boolean(handle),
  });
  const change = useMutation({
    mutationFn: (input: AuthorAction) =>
      apiRequest<{ count: number; linked_tickets: number; customer_account_exists: boolean }>(
        `${path}/${input.action}-by-author`,
        {
          method: "POST",
          body: input.action === "hide" ? { handle, expected_count: input.count } : { handle },
        },
      ),
    onSuccess: () => invalidateXReviews(client, tenantId),
    onSettled: () => client.invalidateQueries({ queryKey }),
  });
  return { preview, change };
}
