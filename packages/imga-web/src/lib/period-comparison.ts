import type { PeriodStats } from "@/hooks/use-period-comparison";
import type { Locale } from "@/lib/i18n/config";

export function periodName(from: string, to: string, locale: Locale): string {
  const start = new Date(from);
  const end = new Date(to);
  if (!Number.isFinite(start.getTime()) || !Number.isFinite(end.getTime())) return "";
  const fullMonth =
    start.getUTCDate() === 1 &&
    end.getTime() === Date.UTC(start.getUTCFullYear(), start.getUTCMonth() + 1, 0);
  const formatter = new Intl.DateTimeFormat(locale === "tr" ? "tr-TR" : "en-GB", {
    timeZone: "UTC",
    year: "numeric",
    month: fullMonth ? "long" : "short",
    day: fullMonth ? undefined : "numeric",
  });
  return fullMonth
    ? formatter.format(start)
    : `${formatter.format(start)} – ${formatter.format(end)}`;
}

export type Metric = "total" | "nps" | "average" | "negative";

function metricValue(period: PeriodStats, metric: Metric): number | null {
  if (!period.total_reviews) return null;
  switch (metric) {
    case "total":
      return period.total_reviews;
    case "nps":
      return period.nps.score;
    case "average":
      return period.avg_sentiment_score;
    case "negative":
      return (100 * (period.sentiment_counts.NEGATIF ?? 0)) / period.total_reviews;
  }
}

export function compareMetric(
  first: PeriodStats,
  second: PeriodStats,
  metric: Metric,
  locale: Locale,
) {
  const digits = metric === "average" ? 2 : 0;
  const factor = 10 ** digits;
  // Ekranda gösterilen basamağa yuvarlayıp farkı tam sayı üzerinden al.
  const rounded = new Intl.NumberFormat("en-US", {
    useGrouping: false,
    maximumFractionDigits: digits,
  });
  const units = (period: PeriodStats) => {
    const raw = metricValue(period, metric);
    return raw === null ? null : Math.round(Number(rounded.format(raw)) * factor);
  };
  const format = new Intl.NumberFormat(locale === "tr" ? "tr-TR" : "en-US", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
    signDisplay: "negative",
  });
  const display = (n: number | null) => {
    if (n === null) return null;
    const value = format.format(n / factor).replace("-", "−");
    if (metric !== "negative") return value;
    return locale === "tr" ? `%${value}` : `${value}%`;
  };
  const a = units(first);
  const b = units(second);
  const diff = a === null || b === null ? null : b - a;
  return {
    first: display(a),
    second: display(b),
    direction: diff === null ? null : diff === 0 ? "flat" : diff > 0 ? "up" : "down",
    amount: diff === null ? null : format.format(Math.abs(diff) / factor),
    percent:
      metric === "total" && a && diff !== null ? Math.round((Math.abs(diff) * 100) / a) : null,
  };
}

export function categoryShare(period: PeriodStats, code: string): number {
  if (!period.total_reviews) return 0;
  const count = period.category_counts[code] ?? 0;
  // One decimal: the difference shown must equal the two shares shown.
  return Math.round((count * 1000) / period.total_reviews) / 10;
}

export function rankChanges<T extends { code: string; diff: number }>(rows: T[]) {
  const ranked = rows.filter((row) => !["diger", "belirsiz"].includes(row.code.toLowerCase()));
  return {
    rising: ranked
      .filter((row) => row.diff > 0)
      .sort((a, b) => b.diff - a.diff)
      .slice(0, 3),
    falling: ranked
      .filter((row) => row.diff < 0)
      .sort((a, b) => a.diff - b.diff)
      .slice(0, 3),
  };
}
