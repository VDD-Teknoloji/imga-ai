import { expect, test } from "@playwright/test";

import { customerPill } from "@/components/reviews/review-customer";
import { buildReviewFilterParams } from "@/hooks/use-reviews";
import { xImportError } from "@/hooks/use-twitter-fetch";
import { ApiError } from "@/lib/api-client";
import type { Locale } from "@/lib/i18n/config";
import { dictionaries } from "@/lib/i18n/dictionaries";
import type { XImportMeta } from "@/lib/types";
import {
  estimateXImport,
  formatXImportSummary,
  formatXProviderError,
  readBatchId,
  readXPeriod,
  X_PERIODS,
  xImportResultUrl,
} from "@/lib/x-import";

function translate(locale: Locale) {
  return (key: string, vars: Record<string, string | number> = {}) => {
    const value = dictionaries[locale][key];
    if (!value) throw new Error(`Missing ${locale} translation for ${key}`);
    return value.replace(/\{(\w+)\}/g, (_, name: string) => String(vars[name]));
  };
}

test("the X import period round-trips through the URL and defaults to 90 days", () => {
  for (const days of X_PERIODS) {
    const params = new URLSearchParams({ period_days: String(days) });
    expect(readXPeriod(params.get("period_days"))).toBe(days);
  }
  for (const invalid of [null, "", "1", "365days"]) expect(readXPeriod(invalid)).toBe(90);
});

test("the import result URL selects the exact batch even after it finishes", () => {
  const id = "a1b2c3d4-1234-4321-abcd-112233445566";
  const query = new URLSearchParams(xImportResultUrl(id).split("?")[1]);
  expect(readBatchId(query.get("batch_job_id"))).toBe(id);
  for (const invalid of [null, "", "bad/id", id + "?another"]) {
    expect(readBatchId(invalid)).toBeNull();
    expect(xImportResultUrl(invalid)).toBe("/analyze/upload");
  }
});

test("the X upper bound allows one author per post and respects both read caps", () => {
  const tr = estimateXImport(200, 0.005, 0.01, "tr", 10000);
  expect(translate("tr")("analyze.twitter.costGuard", tr)).toBe(
    "En fazla 600 gönderi okunur. Toplam ücret en çok 9,00 USD olur.",
  );
  const en = estimateXImport(1200, 0.006, 0.002, "en", 10000);
  expect(translate("en")("analyze.twitter.costGuard", en)).toBe(
    "Up to 3,000 posts will be read. The total cost is at most 24.00 USD.",
  );
  expect(estimateXImport(250, 0.005, 0.01, "tr", 320)).toEqual({ limit: "320", cost: "4,80" });
  expect(estimateXImport(100, 0.005, 0.01, "tr", 9)).toEqual({ limit: "0", cost: "0,00" });
  expect(estimateXImport(100, 0.005, 0.01, "tr", 10)).toEqual({ limit: "10", cost: "0,15" });
  expect(estimateXImport(100, 0.005, 0, "en", 10)).toEqual({ limit: "10", cost: "0.05" });
});

const meta: XImportMeta = {
  provider: "x",
  endpoint: "all",
  query: '"marka" lang:tr -is:retweet',
  start_time: "2026-09-20T00:00:00Z",
  period_days: 90,
  requested: 200,
  pages: 3,
  fetched: 240,
  distinct_authors: 80,
  dropped: { relevance: 120, already_imported: 30, duplicate: 0 },
  accepted: 90,
  oldest_at: "2026-09-20T12:00:00Z",
  newest_at: "2026-12-19T12:00:00Z",
  estimated_cost_usd: 2,
  read_limit: 600,
  bound_reached: false,
};

test("X accounting includes nonzero drop reasons, date span, cost and an explicit cap warning", () => {
  const summary = formatXImportSummary(meta, "tr", translate("tr"));
  expect(summary).toContain(
    "X'ten 240 gönderi okundu · 150 elendi (alaka dışı 120, zaten kayıtlı 30) · 90 kaydedildi",
  );
  expect(summary).toMatch(/Eyl.*Ara.*2026/);
  expect(summary).toContain("Yaklaşık 2,00 USD");
  expect(summary).not.toContain("okuma sınırına");
  const empty = formatXImportSummary(
    {
      ...meta,
      requested: 80,
      read_limit: 240,
      bound_reached: true,
      accepted: 0,
      dropped: { already_imported: 240 },
      oldest_at: null,
      newest_at: null,
    },
    "en",
    translate("en"),
  );
  expect(empty).toContain("240 excluded (already imported 240) · 0 saved");
  expect(empty).toContain("About 2.00 USD");
  expect(empty).toContain("read limit of 240");
  expect(empty).not.toContain("Invalid Date");
});

test("a partial X import keeps its accounting and displays the provider's local retry time", () => {
  const retry = "2026-12-19T13:30:00Z";
  for (const locale of ["tr", "en"] as const) {
    const t = translate(locale);
    const partial = formatXImportSummary(
      { ...meta, provider_error: "rate_limited", retry_at: retry },
      locale,
      t,
    );
    expect(partial).toContain(formatXImportSummary(meta, locale, t));
    expect(partial).toContain(
      t("analyze.twitter.rateLimited", { time: new Date(retry).toLocaleString(locale) }),
    );
  }
});

test("X budget and access errors have distinct localized messages with the UTC reset in local time", () => {
  const midnight = "2026-12-20T00:00:00Z";
  for (const locale of ["tr", "en"] as const) {
    const t = translate(locale);
    for (const [status, code, key] of [
      [403, "access_denied", "accessDenied"],
      [409, "fetch_active", "fetchActive"],
      [429, "daily_limit_reached", "dailyLimitReset"],
      [503, "budget_unavailable", "budgetUnavailable"],
    ] as const) {
      const detail = code === "daily_limit_reached" ? { code, reset_at: midnight } : { code };
      const error = xImportError(new ApiError(status, "HTTP error", { detail }));
      expect(error?.code).toBe(code);
      const rendered = formatXProviderError(code, error?.retryAt, locale, t);
      const time = new Date(midnight).toLocaleString(locale);
      expect(rendered).toBe(t(`analyze.twitter.${key}`, { time }));
      expect(rendered).not.toBe(t("analyze.twitter.unavailable"));
      if (status === 429) expect(rendered).toContain(time);
    }
    const limited = formatXImportSummary(
      { ...meta, bound_reached: true, daily_limit_reached: true },
      locale,
      t,
    );
    expect(limited).toContain(t("analyze.twitter.dailyLimitReached"));
    expect(limited).not.toContain(t("analyze.twitter.limitReached", { n: meta.read_limit }));
  }
});

test("the archive and summary preserve one exact customer ID with other filters", () => {
  for (const id of ["x-@example", "ms-xyz &+=,1"]) {
    const params = buildReviewFilterParams({ customer_external_id: id, sources: ["twitter"] });
    expect(new URLSearchParams(params.toString()).get("customer_external_id")).toBe(id);
    expect(params.get("sources")).toBe("twitter");
  }
  expect(buildReviewFilterParams({}).has("customer_external_id")).toBe(false);
  expect(customerPill("x-@example", "Example")).toEqual({
    key: "reviews.pill.user",
    value: "@Example",
  });
  expect(customerPill("x-@example").value).toBe("@example");
  expect(customerPill("ms-123")).toEqual({ key: "reviews.pill.customer", value: "ms-123" });
});

test("both languages cover X errors, counters, period choices and customer filters", () => {
  const reasons = [
    "already_imported",
    "duplicate",
    "retweet",
    "too_short",
    "relevance",
    "language",
    "collab",
    "ai",
    "over_target",
    "invalid",
  ];
  for (const locale of ["tr", "en"] as const) {
    const t = translate(locale);
    for (const key of [
      "notConfigured",
      "tokenRejected",
      "accessDenied",
      "fetchActive",
      "budgetUnavailable",
      "dailyLimitReached",
      "dailyLimitReset",
      "dailyRemaining",
      "dailyInsufficient",
      "creditsExhausted",
      "rateLimited",
      "rateLimitedFallback",
      "unavailable",
      "queryTooLong",
      "configFailed",
      "noneAccepted",
      "queryInfo",
      "periodLabel",
      "costGuard",
      "authorCostHelp",
    ]) {
      expect(t(`analyze.twitter.${key}`)).toBeTruthy();
    }
    for (const days of X_PERIODS) expect(t(`analyze.twitter.period.${days}`)).toBeTruthy();
    expect(t("intel.deleteXConfirm")).toContain("X");
    const missing = t("reviews.review.xNotFound");
    const unavailable = t("reviews.review.xUnavailable");
    expect(missing).toContain("X");
    expect(unavailable).toContain("X");
    expect(missing).not.toBe(unavailable);
    for (const reason of reasons)
      expect(t(`analyze.twitter.drop.${reason}`, { n: 15 })).toContain("15");
    for (const key of ["pill.user", "pill.customer", "review.sameUser", "review.sameCustomer"]) {
      expect(t(`reviews.${key}`)).toBeTruthy();
    }
  }
});
