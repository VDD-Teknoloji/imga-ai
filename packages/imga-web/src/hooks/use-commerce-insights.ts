"use client";

import { useMutation, useMutationState, useQuery, useQueryClient } from "@tanstack/react-query";

import { useCreateActionItem } from "@/hooks/use-action-items";
import { ApiError, apiRawFetch, apiRequest } from "@/lib/api-client";
import { useAuthStore } from "@/lib/auth-store";
import type { ActionItem } from "@/lib/types";

export type CommerceLens = "returns" | "sales";
export type CommerceDays = 30 | 90 | 180 | 365;

export interface CommercePeriod {
  start: string;
  end: string;
}

export interface CommerceStats {
  total: number;
  negative: number;
  previous_total: number;
  with_product: number;
  by_kind: { kind: string; count: number }[];
  by_category: { code: string; count: number; negative: number }[];
  by_channel: { channel: string; count: number }[];
  by_product: { product: string; count: number; negative: number }[];
}

export interface CommerceEvidence {
  review_id: string;
  quote: string;
  channel: string | null;
  date: string;
}

export interface CommerceFinding {
  title: string;
  description: string;
  products: string[];
  suggested_action: string;
  effect: CommerceLens | "both";
  priority: "high" | "medium" | "low";
  evidence: CommerceEvidence[];
}

export interface CommerceReport {
  id: string;
  generated_at: string;
  period: CommercePeriod;
  review_count: number;
  sample_count: number;
  model_label: string;
  summary: string;
  findings: CommerceFinding[];
}

export interface CommerceInsights {
  lens: CommerceLens;
  days: CommerceDays;
  period: CommercePeriod;
  stats: CommerceStats;
  report: CommerceReport | null;
}

const errorCodes = [
  "insufficient_data",
  "llm_key_missing",
  "insight_invalid",
  "llm_unavailable",
] as const;
export type CommerceErrorCode = (typeof errorCodes)[number];

export function commerceErrorCode(error: unknown): CommerceErrorCode | null {
  if (!(error instanceof ApiError)) return null;
  const body = error.body;
  if (!body || typeof body !== "object" || !("detail" in body)) return null;
  const detail = body.detail;
  if (!detail || typeof detail !== "object" || !("code" in detail)) return null;
  return errorCodes.find((code) => code === detail.code) ?? null;
}

const endpoint = "/tenants/me/insights/commerce";

export function commerceQueryKey(tenantId: string | null, lens: CommerceLens, days: CommerceDays) {
  return ["commerce-insights", tenantId, lens, days] as const;
}

function activeTenant(state: ReturnType<typeof useAuthStore.getState>) {
  return state.activeContext?.tenant_id ?? null;
}

async function requestForTenant<T>(
  tenantId: string | null,
  send: (signal: AbortSignal) => Promise<T>,
  querySignal?: AbortSignal,
) {
  if (!tenantId || activeTenant(useAuthStore.getState()) !== tenantId) {
    throw new Error("Inactive tenant");
  }
  // Keep the same signal on apiRequest's 401 replay after a tenant switch.
  const controller = new AbortController();
  const signal = querySignal
    ? AbortSignal.any([controller.signal, querySignal])
    : controller.signal;
  const unsubscribe = useAuthStore.subscribe((state) => {
    if (activeTenant(state) !== tenantId) controller.abort();
  });
  try {
    const data = await send(signal);
    signal.throwIfAborted();
    return data;
  } finally {
    unsubscribe();
  }
}

function requireWriteAccess() {
  const { user, activeContext } = useAuthStore.getState();
  const role = activeContext?.role;
  if (!user?.is_super_admin && role !== "tenant_admin" && role !== "analyst") {
    throw new ApiError(403, "Forbidden");
  }
}

export function useCommerceInsights(lens: CommerceLens, days: CommerceDays) {
  const tenantId = useAuthStore(activeTenant);
  return useQuery({
    queryKey: commerceQueryKey(tenantId, lens, days),
    enabled: !!tenantId,
    retry: false,
    queryFn: ({ signal: querySignal }) =>
      requestForTenant(
        tenantId,
        (signal) =>
          apiRequest<CommerceInsights>(`${endpoint}?lens=${lens}&days=${days}`, { signal }),
        querySignal,
      ),
  });
}

export function useGenerateCommerceInsights(lens: CommerceLens, days: CommerceDays) {
  const client = useQueryClient();
  const tenantId = useAuthStore(activeTenant);
  const queryKey = commerceQueryKey(tenantId, lens, days);
  // A long-running request can outlive this tab panel. Read its outcome when the user returns.
  const generations = useMutationState({
    filters: { mutationKey: queryKey, exact: true },
    select: ({ state }) => ({ status: state.status, error: state.error }),
  });
  const mutation = useMutation({
    mutationKey: queryKey,
    networkMode: "always",
    mutationFn: async () => {
      requireWriteAccess();
      return requestForTenant(tenantId, (signal) =>
        apiRequest<CommerceInsights>(endpoint, { method: "POST", body: { lens, days }, signal }),
      );
    },
    onSuccess: async (data) => {
      if (activeTenant(useAuthStore.getState()) !== tenantId) return;
      client.setQueryData(queryKey, data);
      await client.invalidateQueries({ queryKey, exact: true });
    },
  });
  const latest = generations.at(-1);
  return {
    mutate: mutation.mutate,
    mutateAsync: mutation.mutateAsync,
    isPending: mutation.isPending || generations.some(({ status }) => status === "pending"),
    error: latest?.error ?? null,
  };
}

export function useCreateCommerceAction(idempotencyKey: string) {
  const tenantId = useAuthStore(activeTenant);
  return useCreateActionItem({
    networkMode: "always",
    mutationFn: async (body) => {
      requireWriteAccess();
      return requestForTenant(tenantId, async (signal) => {
        const response = await apiRawFetch("/tenants/me/action-items", {
          method: "POST",
          headers: { "Content-Type": "application/json", "Idempotency-Key": idempotencyKey },
          body: JSON.stringify(body),
          signal,
        });
        if (!response.ok) throw new ApiError(response.status, `HTTP ${response.status}`);
        return (await response.json()) as ActionItem;
      });
    },
  });
}
