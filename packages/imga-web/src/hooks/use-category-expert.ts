import { useMutation } from "@tanstack/react-query";

import { ApiError, apiRequest } from "@/lib/api-client";
import type { Locale } from "@/lib/i18n/config";
import type { ReviewDetail } from "@/lib/types";

export interface CategoryExplanation {
  verdict: "supported" | "weak" | "better_fit";
  explanation: string;
  quotes: string[];
  alternative?: { code: string; label: string; reason: string } | null;
  suggested_category?: string | null;
  suggested_label?: string | null;
  model: string;
  created_at: string;
  cached: boolean;
}

interface CategoryRow {
  code: string;
  label: string;
}

export type ExpertEvidence =
  | {
      kind: "category_sentiment";
      rows: (CategoryRow & {
        positive: number;
        neutral: number;
        negative: number;
        negative_share: number;
      })[];
    }
  | {
      kind: "category_churn";
      rows: (CategoryRow & { customers: number; unattributed: number })[];
      unattributed_total: number;
    }
  | { kind: "category_explanation"; review_id: string; explanation: CategoryExplanation }
  | { kind: "category_reference" };

export function explanationKey(
  review: Pick<
    ReviewDetail,
    "id" | "text_hash" | "categorization" | "company_perspective" | "overrides_applied"
  >,
) {
  return JSON.stringify([
    review.id,
    review.text_hash,
    review.categorization.primary,
    review.company_perspective.code,
    review.overrides_applied,
  ]);
}

export function expertError(error: unknown, locale: Locale, t: (key: string) => string) {
  if (!(error instanceof ApiError)) return null;
  const body = error.body;
  if (!body || typeof body !== "object" || !("detail" in body)) return null;
  const { detail } = body;
  if (!detail || typeof detail !== "object" || !("code" in detail)) return null;
  switch (detail.code) {
    case "not_configured":
    case "credit_exhausted":
    case "rate_limited":
    case "timeout":
    case "provider_error":
      return t(`expert.error.${detail.code}`);
  }
  if (locale === "en" && "message_en" in detail && typeof detail.message_en === "string")
    return detail.message_en;
  return "message_tr" in detail && typeof detail.message_tr === "string" ? detail.message_tr : null;
}

export function useCategoryExplanation(reviewId: string) {
  return useMutation({
    gcTime: 0,
    retry: false,
    mutationFn: (force: boolean) =>
      apiRequest<CategoryExplanation>(`/tenants/me/reviews/${reviewId}/category-explanation`, {
        method: "POST",
        body: { force },
      }),
  });
}
