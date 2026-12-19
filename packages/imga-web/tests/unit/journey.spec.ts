import { expect, test } from "@playwright/test";

import { buildJourneyParams } from "@/hooks/use-journey";
import { buildReviewFilterParams } from "@/hooks/use-reviews";
import { JOURNEY_STAGES, journeyReviewsHref } from "@/lib/journey";

test("every stage excludes flagged reviews by default and has a separate negative link", () => {
  for (const stage of JOURNEY_STAGES) {
    for (const negativeOnly of [false, true]) {
      const href = journeyReviewsHref(stage, {}, negativeOnly);
      const [path, query] = href.split("?");
      expect(path).toBe("/reviews");
      expect(Object.fromEntries(new URLSearchParams(query))).toEqual({
        journey_stages: stage,
        include_flagged: "false",
        ...(negativeOnly ? { sentiment_labels: "NEGATIF" } : {}),
      });
    }
  }
});

test("preserves date-only URLs, uploads and sources with the same day boundaries as the card", () => {
  const filters = {
    date_from: "2026-09-20",
    date_to: "2026-12-19",
    batch_job_id: "upload-7",
    sources: ["twitter", "customer service"],
    include_flagged: false,
  };
  const href = journeyReviewsHref("teslimat", filters, true);
  const params = new URLSearchParams(href.split("?")[1]);
  expect(Object.fromEntries(params)).toEqual({
    journey_stages: "teslimat",
    date_from: filters.date_from,
    date_to: filters.date_to,
    batch_job_id: filters.batch_job_id,
    sources: "twitter,customer service",
    sentiment_labels: "NEGATIF",
    include_flagged: "false",
  });
  const archive = buildReviewFilterParams({
    date_from: params.get("date_from") ?? undefined,
    date_to: params.get("date_to") ?? undefined,
    batch_job_id: params.get("batch_job_id") ?? undefined,
    sources: params.get("sources")?.split(","),
  });
  expect(Object.fromEntries(archive)).toEqual(Object.fromEntries(buildJourneyParams(filters)));
});

test("uses the archive's inclusive default when requested and retains one-sided dates", () => {
  const href = journeyReviewsHref("destek", { date_from: "2026-10-01", include_flagged: true });
  expect(Object.fromEntries(new URLSearchParams(href.split("?")[1]))).toEqual({
    journey_stages: "destek",
    date_from: "2026-10-01",
  });
});

test("the Twitter footer opens only valid, unstaged Twitter reviews", () => {
  const href = journeyReviewsHref("atanmamis", { sources: ["twitter"] });
  expect(Object.fromEntries(new URLSearchParams(href.split("?")[1]))).toEqual({
    journey_stages: "atanmamis",
    sources: "twitter",
    include_flagged: "false",
  });
});
