"use client";

import {
  CalendarRange,
  ChartColumn,
  Gauge,
  MessageSquare,
  Smile,
  TrendingDown,
  type LucideIcon,
} from "lucide-react";

import { useTranslation } from "@/lib/i18n/use-translation";
import {
  BRIEFING_PERIOD_LABELS,
  type BriefingKpiChange,
  type ExecutiveBriefing,
} from "@/lib/types";
import { turkishPossessiveSuffix } from "@/lib/satisfaction";
import { sentimentScoreBucket } from "@/lib/sentiment-score";

type MetricKey = "total" | "nps" | "sentiment" | "negative" | "other";

/** Backend her zaman sabit dört Türkçe etiketten birini gönderir
 *  (executive_briefing_service.py _KPI_METRICS) — UI dilinden bağımsız.
 *  Anahtarlar metin eşleşmesiyle çıkarılır, çeviri anahtarı DEĞİLDİR. */
function metricKey(label: string): MetricKey {
  if (label.includes("Toplam")) return "total";
  if (label.includes("NPS")) return "nps";
  if (label.includes("Duygu")) return "sentiment";
  if (label.includes("Negatif") || label.includes("Olumsuz")) return "negative";
  return "other";
}

const METRIC_ICONS: Readonly<Record<MetricKey, LucideIcon>> = {
  total: MessageSquare,
  nps: Gauge,
  sentiment: Smile,
  negative: TrendingDown,
  other: ChartColumn,
};

function negativeCount(kpi: BriefingKpiChange, total: number): number | null {
  if (kpi.negative_count !== undefined) return kpi.negative_count;
  // Eski özetlerde yalnız iki ondalığa yuvarlanmış oran var.
  // Yuvarlama aralığında birden fazla tam sayı varsa adet belirsizdir.
  const percent = Math.round(kpi.current * 100);
  const min = Math.max(0, Math.ceil(((2 * percent - 1) * total) / 200));
  const max = Math.min(total, Math.floor(((2 * percent + 1) * total) / 200));
  return min === max ? min : null;
}

function countSuffix(count: number) {
  // Yardımcı 0–100 aralığında çalışır. Büyük sayılarda son okunan sözcüğü kullan.
  if (count % 100 || count === 0) return turkishPossessiveSuffix(count % 100);
  if (count % 1000) return turkishPossessiveSuffix(100);
  if (count % 1000000) return turkishPossessiveSuffix(1); // bin
  return turkishPossessiveSuffix(count % 1000000000 ? 10 : 40); // milyon / milyar
}

function KpiTile({ kpi, total }: { kpi: BriefingKpiChange; total?: BriefingKpiChange }) {
  const { t, locale } = useTranslation();
  const key = metricKey(kpi.metric);
  const Icon = METRIC_ICONS[key];
  const language = locale === "tr" ? "tr-TR" : "en-US";
  const nf = new Intl.NumberFormat(language);
  const score = new Intl.NumberFormat(language, {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
  const missing = t("briefing.kpi.missing");
  const hasCurrent =
    kpi.current_has_data !== false && total?.current !== 0 && Number.isFinite(kpi.current);
  const hasPrevious =
    kpi.previous_has_data !== false && total?.previous !== 0 && Number.isFinite(kpi.previous);

  function value(n: number) {
    if (key === "total") return nf.format(n);
    if (key === "negative") return n.toLocaleString(language, { style: "percent" });
    return score.format(n).replace("-", "−");
  }

  let current = hasCurrent ? value(kpi.current) : missing;
  let comparison = t("briefing.kpi.previous", {
    value: hasPrevious ? value(kpi.previous) : missing,
  });
  if (hasCurrent && key === "sentiment") {
    const reading = t(`dashboard.executiveHero.scoreBucket.${sentimentScoreBucket(kpi.current)}`);
    current = t("briefing.kpi.reading", { value: current, reading });
  }
  if (hasCurrent && key === "negative") {
    if (total && total.current > 0) {
      const count = negativeCount(kpi, total.current);
      if (count !== null)
        current = t("briefing.kpi.ratio", {
          share: current,
          total: nf.format(total.current),
          count: nf.format(count),
          suffix: countSuffix(count),
        });
    }
    if (hasPrevious) {
      const points = Math.round(100 * kpi.current) - Math.round(100 * kpi.previous);
      comparison = t("briefing.kpi.points", {
        value: points.toLocaleString(language, { signDisplay: "exceptZero" }).replace("-", "−"),
      });
    }
  }

  return (
    <div className="rise-in bg-muted/40 flex min-w-0 flex-col gap-1.5 rounded-2xl p-3.5">
      <h3 className="flex items-center gap-2 text-sm font-medium">
        <Icon className="text-muted-foreground size-4 shrink-0" aria-hidden />
        {key === "other" ? kpi.metric : t(`briefing.kpi.${key}`)}
      </h3>
      <p className="text-lg font-semibold tracking-tight tabular-nums">{current}</p>
      {key === "sentiment" && (
        <p className="text-muted-foreground text-xs">{t("briefing.kpi.scale")}</p>
      )}
      <p className="text-muted-foreground mt-auto text-xs tabular-nums">{comparison}</p>
    </div>
  );
}

export function BriefingHero({ briefing }: { briefing: ExecutiveBriefing }) {
  const { t, locale } = useTranslation();
  const total = briefing.kpi_changes.find((kpi) => metricKey(kpi.metric) === "total");
  const dates = new Intl.DateTimeFormat(locale === "tr" ? "tr-TR" : "en-GB", {
    day: "numeric",
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  });
  const range = t("briefing.hero.range", {
    from: dates.format(new Date(briefing.date_from)),
    to: dates.format(new Date(briefing.date_to)),
  });
  const scope =
    total?.current === 0
      ? t("briefing.hero.empty", { range })
      : total && Number.isFinite(total.current)
        ? t("briefing.hero.scope", {
            range,
            count: total.current.toLocaleString(locale === "tr" ? "tr-TR" : "en-US"),
          })
        : t("briefing.hero.scopeUnknown", { range });

  return (
    <section
      className="rise-in shadow-soft bg-card ring-foreground/5 rounded-3xl p-6 wrap-anywhere ring-1 md:p-8"
      aria-label={t("briefing.hero.aria")}
    >
      <p className="text-muted-foreground flex items-center gap-2 text-sm">
        <CalendarRange className="size-4 shrink-0" aria-hidden />
        {t("briefing.period.label")}:{" "}
        {t(`briefing.period.${briefing.period}`) || BRIEFING_PERIOD_LABELS[briefing.period]}
      </p>
      <h2 className="mt-2 text-2xl leading-tight font-semibold tracking-tight md:text-3xl">
        {briefing.headline}
      </h2>
      <p className="text-muted-foreground mt-3 text-sm leading-relaxed">{scope}</p>
      <div
        className={`mt-6 grid grid-cols-1 gap-3 sm:grid-cols-2 ${briefing.kpi_changes.length === 3 ? "md:grid-cols-3" : ""}`}
      >
        {briefing.kpi_changes.slice(0, 4).map((kpi) => (
          <KpiTile key={kpi.metric} kpi={kpi} total={total} />
        ))}
      </div>
    </section>
  );
}
