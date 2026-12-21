"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { apiRequest } from "@/lib/api-client";
import type { BatchJobStatus } from "@/lib/types";

export interface AdminBatch {
  id: string;
  file_name: string;
  total_rows: number;
  succeeded_rows: number;
  created_at: string;
  status: BatchJobStatus;
  deleted_at: string | null;
}

export function canRemoveBatch(batch: AdminBatch) {
  return batch.deleted_at === null && ["completed", "failed", "cancelled"].includes(batch.status);
}

interface Move {
  move_from: string;
  move_into: string;
}

export function batchMove(date: string, targetId: string, targets: AdminBatch[]): Move | null {
  if (!targets.some((batch) => batch.id === targetId)) return null;
  // A date alone parses as UTC. Use midnight in the operator's local time zone.
  const from = new Date(`${date}T00:00:00`);
  if (Number.isNaN(from.getTime())) return null;
  return { move_from: from.toISOString(), move_into: targetId };
}

export type BatchAction =
  | { action: "remove"; id: string; move?: Move }
  | { action: "restore"; id: string };

interface BatchChange {
  removed: number;
  moved: number;
  restored: number;
}

export const adminBatchesKey = (tenantId: string) => ["admin-batches", tenantId] as const;

export function useAdminBatches(tenantId: string) {
  const client = useQueryClient();
  const queryKey = adminBatchesKey(tenantId);
  const path = `/admin/tenants/${encodeURIComponent(tenantId)}/batches`;
  const list = useQuery({
    queryKey,
    queryFn: ({ signal }) => apiRequest<AdminBatch[]>(path, { signal }),
  });
  const change = useMutation({
    mutationFn: (input: BatchAction) =>
      apiRequest<BatchChange>(`${path}/${encodeURIComponent(input.id)}/${input.action}`, {
        method: "POST",
        body: input.action === "remove" ? (input.move ?? {}) : undefined,
      }),
    onSuccess: () => {
      for (const key of [
        "batch-history",
        "batch-active",
        "batch-job",
        "batch-quality-report",
        "category-setup",
        "twitter-fetch-job",
        "reviews",
        "reviews-summary",
        "review-detail",
        "executive-overview",
      ]) {
        void client.invalidateQueries({ queryKey: [key] });
      }
      void client.invalidateQueries({ queryKey: ["admin-x-author", tenantId] });
      void client.invalidateQueries({ queryKey: ["admin-data-connections", tenantId] });
      void client.invalidateQueries({ queryKey: ["trendyol-import", tenantId] });
      void client.invalidateQueries({ queryKey: ["intelligence", tenantId] });
    },
    onSettled: () => client.invalidateQueries({ queryKey }),
  });
  return { list, change };
}
