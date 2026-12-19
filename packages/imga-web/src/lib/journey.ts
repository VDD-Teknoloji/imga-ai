// Müşteri yolculuğu aşaması (migration 0052) — yorum başına LLM kararı.

export const JOURNEY_STAGES = [
  "kesif",
  "degerlendirme",
  "satin_alma",
  "teslimat",
  "kullanim",
  "destek",
  "sadakat",
  "ayrilma",
] as const;

export type JourneyStage = (typeof JOURNEY_STAGES)[number];

/** URL/filtre sözlüğü: gerçek kodlar + "atanmamis" (journey_stage IS NULL). */
export const JOURNEY_FILTER_VALUES = [...JOURNEY_STAGES, "atanmamis"] as const;
export type JourneyFilterValue = (typeof JOURNEY_FILTER_VALUES)[number];

const STAGE_SET: ReadonlySet<string> = new Set(JOURNEY_STAGES);

export function isJourneyStage(value: string | null | undefined): value is JourneyStage {
  return typeof value === "string" && STAGE_SET.has(value);
}

/** i18n anahtarı — insights.ts `reviews.journey.*` (atanmamis dahil).
 *  Bilinmeyen kod (şema kayması) ham string olarak geri döner. */
export function journeyLabelKey(value: string | null | undefined): string {
  if (value === null || value === undefined || value === "") return "reviews.journey.atanmamis";
  return isJourneyStage(value) || value === "atanmamis" ? `reviews.journey.${value}` : value;
}

export interface JourneyDistributionFilters {
  date_from?: string;
  date_to?: string;
  include_flagged?: boolean;
  sources?: string[];
  batch_job_id?: string;
}

export function journeyReviewsHref(
  stage: JourneyFilterValue,
  filters: JourneyDistributionFilters,
  negativeOnly = false,
): string {
  const params = new URLSearchParams({ journey_stages: stage });
  if (filters.date_from) params.set("date_from", filters.date_from);
  if (filters.date_to) params.set("date_to", filters.date_to);
  if (filters.batch_job_id) params.set("batch_job_id", filters.batch_job_id);
  if (filters.sources?.length) params.set("sources", filters.sources.join(","));
  // Arşiv, analitikten farklı olarak düşük kaliteli yorumları varsayılan olarak içerir.
  if (!filters.include_flagged) params.set("include_flagged", "false");
  if (negativeOnly) params.set("sentiment_labels", "NEGATIF");
  return `/reviews?${params}`;
}
