import type { Locale } from "@/lib/i18n/config";
import type { XImportMeta } from "@/lib/types";

type Translate = (key: string, vars?: Record<string, string | number>) => string;

export const X_PERIODS = [7, 30, 90, 365] as const;
export type XPeriod = (typeof X_PERIODS)[number];

export function readXPeriod(value: string | null): XPeriod {
  return X_PERIODS.find((days) => String(days) === value) ?? 90;
}

export function readBatchId(value: string | null): string | null {
  return value && /^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/i.test(value)
    ? value.toLowerCase()
    : null;
}

export function xImportResultUrl(batchId: string | null | undefined): string {
  const id = readBatchId(batchId ?? null);
  return id ? `/analyze/upload?batch_job_id=${id}` : "/analyze/upload";
}

export function formatXCost(usd: number, locale: Locale): string {
  return usd.toLocaleString(locale, { minimumFractionDigits: 2, maximumFractionDigits: 4 });
}

// X accepts pages of at least ten posts, even for the final request.
export const X_MIN_READS = 10;

export function estimateXImport(
  count: number,
  postPrice: number,
  userPrice: number,
  locale: Locale,
  remaining: number,
) {
  const limit = remaining < X_MIN_READS ? 0 : Math.min(3 * count, 3000, remaining);
  const cost = limit * (postPrice + userPrice);
  return { limit: limit.toLocaleString(locale), cost: formatXCost(cost, locale) };
}

export function formatXProviderError(
  code: string | null,
  retryAt: string | null | undefined,
  locale: string,
  t: Translate,
): string {
  switch (code) {
    case "token_missing":
      return t("analyze.twitter.notConfigured");
    case "token_rejected":
      return t("analyze.twitter.tokenRejected");
    case "access_denied":
      return t("analyze.twitter.accessDenied");
    case "fetch_active":
      return t("analyze.twitter.fetchActive");
    case "budget_unavailable":
      return t("analyze.twitter.budgetUnavailable");
    case "daily_limit_reached":
      return retryAt
        ? t("analyze.twitter.dailyLimitReset", { time: new Date(retryAt).toLocaleString(locale) })
        : t("analyze.twitter.dailyLimitReached");
    case "credits_exhausted":
      return t("analyze.twitter.creditsExhausted");
    case "query_too_long":
      return t("analyze.twitter.queryTooLong");
    case "rate_limited":
      return retryAt
        ? t("analyze.twitter.rateLimited", { time: new Date(retryAt).toLocaleString(locale) })
        : t("analyze.twitter.rateLimitedFallback");
    case "fetch_failed":
      return t("analyze.twitter.unavailable");
    default:
      return t("analyze.twitter.failed");
  }
}

export function formatXImportSummary(meta: XImportMeta, locale: Locale, t: Translate): string {
  const reasons = Object.entries(meta.dropped)
    .filter(([, count]) => count > 0)
    .map(([reason, count]) =>
      t(`analyze.twitter.drop.${reason}`, { n: count.toLocaleString(locale) }),
    )
    .join(", ");
  const parts = [
    t("analyze.twitter.summary", {
      fetched: meta.fetched.toLocaleString(locale),
      dropped: (meta.fetched - meta.accepted).toLocaleString(locale),
      reasons: reasons ? ` (${reasons})` : "",
      accepted: meta.accepted.toLocaleString(locale),
    }),
  ];
  if (meta.oldest_at && meta.newest_at) {
    const dates = new Intl.DateTimeFormat(locale, {
      day: "numeric",
      month: "short",
      year: "numeric",
    });
    parts.push(dates.formatRange(new Date(meta.oldest_at), new Date(meta.newest_at)));
  }
  parts.push(
    t("analyze.twitter.estimatedCost", { cost: formatXCost(meta.estimated_cost_usd, locale) }),
  );
  if (meta.daily_limit_reached || meta.provider_error === "daily_limit_reached") {
    if (meta.provider_error !== "daily_limit_reached")
      parts.push(t("analyze.twitter.dailyLimitReached"));
  } else if (meta.bound_reached && meta.accepted < meta.requested) {
    parts.push(t("analyze.twitter.limitReached", { n: meta.read_limit.toLocaleString(locale) }));
  }
  if (meta.provider_error) {
    parts.push(formatXProviderError(meta.provider_error, meta.retry_at, locale, t));
  }
  return parts.join(" · ");
}
