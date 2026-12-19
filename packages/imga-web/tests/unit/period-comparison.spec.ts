import { expect, test } from "@playwright/test";
import type { PeriodStats } from "@/hooks/use-period-comparison";
import { categoryShare, compareMetric, periodName, rankChanges } from "@/lib/period-comparison";

const bucket = { total: 0, negatif: 0 };
const first: PeriodStats = {
  date_from: "2026-06-01",
  date_to: "2026-06-30",
  total_reviews: 120,
  sentiment_counts: { NEGATIF: 38 },
  category_counts: {},
  nps: {
    score: 12.46,
    total_count: 0,
    coverage_percent: 0,
    detractor_count: 0,
    passive_count: 0,
    promoter_count: 0,
  },
  experience: { dijital: bucket, operasyonel: bucket, atanmamis: bucket },
  avg_sentiment_score: -0.214,
};
const second = {
  ...first,
  total_reviews: 95,
  sentiment_counts: { NEGATIF: 39 },
  nps: { ...first.nps, score: 12.52 },
  avg_sentiment_score: -0.226,
};

test("calendar names distinguish leap months and partial or cross-year ranges", () => {
  expect(periodName(first.date_from, first.date_to, "tr")).toBe("Haziran 2026");
  expect(periodName("2024-02-01", "2024-02-29", "en")).toBe("February 2024");
  expect(periodName("2026-06-01", "2026-06-14", "tr")).toBe("1 Haz 2026 – 14 Haz 2026");
  expect(periodName("2025-12-31", "2026-01-01", "tr")).toBe("31 Ara 2025 – 1 Oca 2026");
  expect(periodName("", "2026-01-01", "tr")).toBe("");
});
test("changes use the rounded values shown on screen", () => {
  expect(compareMetric(first, second, "average", "tr")).toMatchObject({
    first: "−0,21",
    second: "−0,23",
    direction: "down",
    amount: "0,02",
  });
  expect(compareMetric(first, second, "total", "tr")).toMatchObject({
    first: "120",
    second: "95",
    amount: "25",
    percent: 21,
    direction: "down",
  });
  expect(compareMetric(first, second, "negative", "tr")).toMatchObject({
    first: "%32",
    second: "%41",
    amount: "9",
    direction: "up",
  });
  expect(compareMetric(first, second, "nps", "en")).toMatchObject({
    first: "12",
    second: "13",
    amount: "1",
  });
  expect(
    compareMetric(
      { ...first, avg_sentiment_score: -0.003 },
      { ...second, avg_sentiment_score: 0 },
      "average",
      "tr",
    ),
  ).toMatchObject({ first: "0,00", direction: "flat" });
});
test("missing data cannot produce a change", () => {
  for (const metric of ["total", "negative", "average", "nps"] as const) {
    expect(compareMetric({ ...first, total_reviews: 0 }, second, metric, "tr")).toMatchObject({
      first: null,
      direction: null,
      amount: null,
      percent: null,
    });
  }
  expect(
    compareMetric(first, { ...second, nps: { ...second.nps, score: null } }, "nps", "en").second,
  ).toBeNull();
});
test("category shares round to one decimal and handle empty periods", () => {
  const period = { ...first, total_reviews: 10000, category_counts: { delivery: 1006 } };
  expect(categoryShare(period, "delivery")).toBe(10.1);
  expect(categoryShare(period, "missing")).toBe(0);
  expect(categoryShare({ ...period, total_reviews: 0 }, "delivery")).toBe(0);
});

test("share rankings stay disjoint, capped and empty in the absent direction", () => {
  const rows = [1, 0, 4, 3, 2, -1, -4, -3, -2].map((diff) => ({ code: String(diff), diff }));
  const ranked = rankChanges([...rows, { code: "belirsiz", diff: 9 }, { code: "diger", diff: -9 }]);
  expect(ranked.rising.map((r) => r.diff)).toEqual([4, 3, 2]);
  expect(ranked.falling.map((r) => r.diff)).toEqual([-4, -3, -2]);
  expect(rankChanges(ranked.rising).falling).toEqual([]);
  expect(rankChanges(ranked.falling).rising).toEqual([]);
});
