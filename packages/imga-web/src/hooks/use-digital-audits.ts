"use client";

import { useMutation, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";

import { ApiError, apiRawFetch, apiRequest } from "@/lib/api-client";

export type AuditStatus = "queued" | "running" | "succeeded" | "failed" | "cancelled";

export interface AuditArtifact {
  name: "deck.html" | "evidence.md" | "brief.md";
  kind: "deck" | "evidence" | "brief";
  filename: string;
  size: number;
}

export interface AuditUsage {
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  cache_write_tokens: number;
  cost_usd: number;
  turns: number;
}

export interface AuditSummary {
  id: string;
  target_url: string;
  target_host: string;
  competitors: string[];
  notes: string;
  mode: "full" | "quick";
  quality: "standard" | "high";
  model: string;
  language: "tr" | "en";
  status: AuditStatus;
  cancel_requested: boolean;
  phase: string | null;
  usage: AuditUsage;
  error_code: string | null;
  error_message: string | null;
  artifacts: AuditArtifact[];
  created_by_email: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

export interface AuditDetail extends AuditSummary {
  summary: string | null;
  activity: { at: string; kind: "text" | "tool" | "error"; text: string }[];
}

export interface AuditConfig {
  enabled: boolean;
  qualities: { key: AuditSummary["quality"]; model: string; max_budget_usd: number }[];
  max_minutes: number;
  max_competitors: number;
}

export type CreateAuditInput = Pick<
  AuditSummary,
  "competitors" | "notes" | "mode" | "quality" | "language"
> & { url: string };

const requestCodes = [
  "invalid_url",
  "invalid_competitors",
  "invalid_notes",
  "queue_full",
  "audit_runner_unconfigured",
  "audit_active",
] as const;

export function digitalAuditErrorCode(error: unknown) {
  const body = error instanceof ApiError ? error.body : error;
  const detail =
    body && typeof body === "object" && "detail" in body && !("code" in body) ? body.detail : body;
  const code = detail && typeof detail === "object" && "code" in detail ? detail.code : detail;
  return requestCodes.find((known) => known === code) ?? null;
}

export function isActiveAudit(status: AuditStatus) {
  return status === "queued" || status === "running";
}

const endpoint = "/admin/digital-audits";
const pollInterval = 5_000;
export const digitalAuditKeys = {
  config: ["admin-digital-audits", "config"] as const,
  list: ["admin-digital-audits", "list"] as const,
  detail: (id: string | null) => ["admin-digital-audits", "detail", id] as const,
};

function auditPath(id: string | null) {
  if (!id) throw new Error("Denetim kimliği eksik.");
  return `${endpoint}/${encodeURIComponent(id)}`;
}

export function useDigitalAuditConfig() {
  return useQuery({
    queryKey: digitalAuditKeys.config,
    queryFn: ({ signal }) => apiRequest<AuditConfig>(`${endpoint}/config`, { signal }),
    refetchOnWindowFocus: "always",
  });
}

export function useDigitalAudits() {
  return useQuery({
    queryKey: digitalAuditKeys.list,
    queryFn: ({ signal }) => apiRequest<{ items: AuditSummary[] }>(endpoint, { signal }),
    refetchInterval: ({ state }) =>
      state.data?.items.some(({ status }) => isActiveAudit(status)) ? pollInterval : false,
    refetchOnWindowFocus: "always",
  });
}

export function useDigitalAudit(id: string | null, hasActiveAudits: boolean) {
  return useQuery({
    queryKey: digitalAuditKeys.detail(id),
    enabled: !!id,
    queryFn: ({ signal }) => apiRequest<AuditDetail>(auditPath(id), { signal }),
    // The list may receive the final status one poll before the open detail does.
    refetchInterval: ({ state }) =>
      id && (hasActiveAudits || (state.data && isActiveAudit(state.data.status)))
        ? pollInterval
        : false,
    refetchOnWindowFocus: "always",
  });
}

async function updateAudit(client: QueryClient, audit: AuditDetail) {
  const queryKey = digitalAuditKeys.detail(audit.id);
  await client.cancelQueries({ queryKey, exact: true });
  client.setQueryData(queryKey, audit);
  await client.invalidateQueries({ queryKey: digitalAuditKeys.list });
}

export function useCreateDigitalAudit() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: CreateAuditInput) =>
      apiRequest<AuditDetail>(endpoint, { method: "POST", body }),
    onSuccess: (audit) => updateAudit(client, audit),
  });
}

export function useCancelDigitalAudit() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (id: string) =>
      apiRequest<AuditDetail>(`${auditPath(id)}/cancel`, { method: "POST" }),
    onSuccess: (audit) => updateAudit(client, audit),
  });
}

export function useDeleteDigitalAudit() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => apiRequest<void>(auditPath(id), { method: "DELETE" }),
    onSuccess: (_, id) => {
      client.removeQueries({ queryKey: digitalAuditKeys.detail(id), exact: true });
      return client.invalidateQueries({ queryKey: digitalAuditKeys.list });
    },
  });
}

const artifactFilenames = {
  deck: "deck.html",
  evidence: "evidence.md",
  brief: "brief.md",
} satisfies Record<AuditArtifact["kind"], AuditArtifact["name"]>;

export async function downloadAuditArtifact(id: string, artifact: AuditArtifact) {
  const response = await apiRawFetch(`${auditPath(id)}/files/${encodeURIComponent(artifact.name)}`);
  if (!response.ok) throw new ApiError(response.status, "Dosya indirilemedi.");
  const file = new Blob([await response.arrayBuffer()], { type: "application/octet-stream" });
  const anchor = document.createElement("a");
  const url = URL.createObjectURL(file);
  try {
    anchor.href = url;
    anchor.download = artifact.filename.trim() || artifactFilenames[artifact.kind];
    document.body.appendChild(anchor);
    anchor.click();
  } finally {
    anchor.remove();
    // Let the browser start reading the object URL before releasing it.
    setTimeout(() => URL.revokeObjectURL(url), 0);
  }
}
