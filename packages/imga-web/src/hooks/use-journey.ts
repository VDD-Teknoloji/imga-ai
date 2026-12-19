"use client";

import { useQuery } from "@tanstack/react-query";

import { apiRequest } from "@/lib/api-client";
import type { JourneyDistributionFilters, JourneyStage } from "@/lib/journey";

export interface JourneyStageRow {
  stage: JourneyStage | string;
  total: number;
  negatif: number;
}

export interface JourneyDistribution {
  /** Yalnız aşaması atanmış satırların toplamı. */
  total: number;
  /** Yolculuk sırasında, her kod için dolu (0 dahil). */
  stages: JourneyStageRow[];
  atanmamis: { total: number; negatif: number };
}

// use-experience.ts ile aynı genişletme: uç datetime bekler, URL tarih
// taşır; yarım yazılmış tarih düşürülür.
function dateOnlyToLocalIso(value: string | undefined, endOfDay: boolean): string | undefined {
  if (!value) return undefined;
  const d = new Date(`${value}${endOfDay ? "T23:59:59" : "T00:00:00"}`);
  return Number.isNaN(d.getTime()) ? undefined : d.toISOString();
}

export function buildJourneyParams(filters: JourneyDistributionFilters): URLSearchParams {
  const params = new URLSearchParams();
  const from = dateOnlyToLocalIso(filters.date_from, false);
  const to = dateOnlyToLocalIso(filters.date_to, true);
  if (from) params.set("date_from", from);
  if (to) params.set("date_to", to);
  if (filters.include_flagged) params.set("include_flagged", "true");
  if (filters.sources?.length) params.set("sources", filters.sources.join(","));
  if (filters.batch_job_id) params.set("batch_job_id", filters.batch_job_id);
  return params;
}

export function useJourneyDistribution(filters: JourneyDistributionFilters, enabled = true) {
  const query = buildJourneyParams(filters).toString();
  return useQuery<JourneyDistribution>({
    queryKey: ["analytics-journey-distribution", query],
    enabled,
    queryFn: () =>
      apiRequest<JourneyDistribution>(`/tenants/me/analytics/journey-distribution?${query}`),
  });
}
