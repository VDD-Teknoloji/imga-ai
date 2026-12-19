"use client";

import { ArrowRight, Scale, Upload } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";

import { Popover, PopoverContent, PopoverTitle, PopoverTrigger } from "@/components/ui/popover";
import { Skeleton } from "@/components/ui/skeleton";
import { useCountUp, useMounted } from "@/hooks/use-count-up";
import type { ExecutiveOverview, ExecutiveSentimentTrend } from "@/hooks/use-executive-overview";
import { useTranslation } from "@/lib/i18n/use-translation";
import {
  experienceScore,
  formatScoreScale,
  satisfactionHeadline,
  turkishPossessiveSuffix,
  type SatisfactionHeadline,
} from "@/lib/satisfaction";
import { sentimentScoreBucket, type SentimentScoreBucket } from "@/lib/sentiment-score";

type Translate = (key: string, vars?: Record<string, string | number>) => string;

type SentimentCounts = ExecutiveOverview["sentiment"];

const HEADLINE_COLOR: Record<SatisfactionHeadline["band"], string> = {
  complaint: "text-red-600 dark:text-red-400",
  mostlyFine: "text-amber-600 dark:text-amber-400",
  fine: "text-emerald-600 dark:text-emerald-400",
};

const SCORE_BUCKET_COLOR: Record<SentimentScoreBucket, string> = {
  veryNegative: "text-red-600 dark:text-red-400",
  negative: "text-red-600 dark:text-red-400",
  neutral: "text-foreground",
  positive: "text-emerald-600 dark:text-emerald-400",
  veryPositive: "text-emerald-600 dark:text-emerald-400",
};

function Headline({ headline }: { headline: SatisfactionHeadline }) {
  const { t, locale } = useTranslation();
  const numberLocale = locale === "en" ? "en-US" : "tr-TR";
  const pct = "pct" in headline ? headline.pct.toLocaleString(numberLocale) : "";
  const vars: Record<string, string> | undefined =
    headline.kind === "fraction"
      ? {
          n: headline.n.toLocaleString(numberLocale),
          k: headline.k.toLocaleString(numberLocale),
          sfx: turkishPossessiveSuffix(headline.k),
        }
      : headline.kind === "few"
        ? { pct, sfx: turkishPossessiveSuffix(headline.pct) }
        : undefined;
  const [prefix, suffix] = t(`dashboard.executiveHero.headline.${headline.kind}`, vars).split(
    "{keyword}",
  );

  return (
    <h2 className="mt-2 text-3xl leading-tight font-semibold tracking-tight md:text-5xl md:leading-[1.1]">
      {prefix}
      <span className={HEADLINE_COLOR[headline.band]}>
        {t(
          headline.kind === "none"
            ? "dashboard.executiveHero.headline.noneKeyword"
            : "dashboard.executiveHero.headline.keyword",
        )}
      </span>
      {suffix}
      {(headline.kind === "fraction" || headline.kind === "nearlyAll") && (
        <span className="text-muted-foreground">
          {" "}
          {t("dashboard.executiveHero.headline.percent", { pct })}
        </span>
      )}
      .
    </h2>
  );
}

interface Props {
  /** Seçili döneme göre pencereli duygu sayıları. */
  sentiment: SentimentCounts | undefined;
  /** Son 30 gün vs önceki 30 gün (dönem filtresinden bağımsız). */
  trend: ExecutiveSentimentTrend | null | undefined;
  isLoading: boolean;
  /** Tenant'ta (tüm zamanlar) hiç yorum var mı? Pencere-boş ile
   *  gerçekten-boş ayrımını bu yapar. */
  hasAnyData: boolean;
  emptyMessage: { title: string; desc: string };
  escalationCount: number;
  /** Sayfadaki aktif dönem filtresi (YYYY-MM-DD) — SatisfactionBar
   *  segment tıklamasında /reviews URL'ine taşınır (WS5). */
  dateFrom?: string;
  dateTo?: string;
  /** Sayfanın rol mantığıyla aynı kaynak (useRoleFlags) — boş durumda
   *  yükleme butonu yalnız yazma yetkisi olan role gösterilir. */
  canWrite: boolean;
  /** Sayfanın UploadFirst bloğu zaten gösteriliyorsa true — hero kendi
   *  yükleme butonunu tekrarlamaz, "yukarıdaki kutuya bırakın" der. */
  hideOwnUpload: boolean;
}

export function ExecutiveHero({
  sentiment,
  trend,
  isLoading,
  hasAnyData,
  emptyMessage,
  escalationCount,
  dateFrom,
  dateTo,
  canWrite,
  hideOwnUpload,
}: Props) {
  const { t, locale } = useTranslation();
  const numberLocale = locale === "en" ? "en-US" : "tr-TR";
  const router = useRouter();
  if (isLoading || !sentiment) {
    return <Skeleton className="h-72 w-full rounded-3xl" />;
  }

  const { POZITIF, NEGATIF, total } = sentiment;
  const escalationParams = new URLSearchParams({ content_types: "escalation" });
  if (dateFrom) escalationParams.set("date_from", dateFrom);
  if (dateTo) escalationParams.set("date_to", dateTo);
  const notice = escalationCount > 0 && (
    <div className="text-sentiment-negative flex min-w-0 basis-full items-start gap-2 text-sm sm:flex-1 sm:basis-64">
      <Scale className="mt-0.5 size-4 shrink-0" aria-hidden />
      <div>
        <p>
          {t(
            escalationCount === 1
              ? "dashboard.executiveHero.escalationOne"
              : "dashboard.executiveHero.escalation",
            { n: escalationCount.toLocaleString(numberLocale) },
          )}
        </p>
        <Link
          href={`/reviews?${escalationParams}`}
          className="font-semibold underline underline-offset-4 hover:opacity-80"
        >
          {t("dashboard.executiveHero.escalationCta")}
        </Link>
      </div>
    </div>
  );

  if (total === 0 && !hasAnyData) {
    // Üç durum: yazma yetkisi yoksa yükleme daveti anlamsız (403'e
    // giderdi); UploadFirst kutusu zaten üstte açıksa hero kendi
    // butonunu tekrarlamaz — yukarıyı işaret eder.
    const emptyDesc = !canWrite
      ? t("dashboard.executiveHero.empty.noWriteAccess")
      : hideOwnUpload
        ? t("dashboard.executiveHero.empty.descPointUp")
        : t("dashboard.executiveHero.empty.desc");
    return (
      <section className="rise-in shadow-soft bg-card ring-foreground/5 rounded-3xl p-8 text-center ring-1 md:p-12">
        <h2 className="text-2xl font-semibold tracking-tight md:text-3xl">
          {t("dashboard.executiveHero.empty.title")}
        </h2>
        <p className="text-muted-foreground mx-auto mt-3 max-w-xl text-base leading-relaxed">
          {emptyDesc}
        </p>
        {canWrite && !hideOwnUpload && (
          <Link
            href="/analyze/upload"
            className="bg-primary text-primary-foreground hover:bg-primary/90 mt-7 inline-flex items-center gap-2 rounded-2xl px-6 py-3 text-sm font-semibold transition-colors"
          >
            <Upload className="size-4" aria-hidden /> {t("dashboard.executiveHero.empty.upload")}
          </Link>
        )}
        {notice && <div className="mt-4 flex justify-center text-left">{notice}</div>}
      </section>
    );
  }

  const headline = satisfactionHeadline(NEGATIF, total);
  if (!headline) {
    return (
      <section className="rise-in shadow-soft bg-card ring-foreground/5 rounded-3xl p-8 ring-1 md:p-10">
        <h2 className="text-xl font-semibold tracking-tight md:text-2xl">{emptyMessage.title}</h2>
        <p className="text-muted-foreground mt-2 max-w-xl text-sm leading-relaxed">
          {emptyMessage.desc}
        </p>
        {notice && <div className="mt-4">{notice}</div>}
      </section>
    );
  }

  const posPct = Math.round((POZITIF / total) * 100);
  const negPct = Math.round((NEGATIF / total) * 100);
  const notrPct = Math.max(0, 100 - posPct - negPct);
  const result = experienceScore(POZITIF, NEGATIF, total);
  const scoreBucket = sentimentScoreBucket(result.x);
  // WS5 — segment tıklaması /reviews'e duyguya göre filtrelenmiş gider;
  // sayfanın aktif dönem filtresi varsa (dateFrom/dateTo) o da taşınır
  // (heatmap-tab.tsx handleCellClick ile aynı URLSearchParams deseni).
  function handleSegmentClick(sentimentLabel: "POZITIF" | "NÖTR" | "NEGATIF") {
    const params = new URLSearchParams();
    params.set("sentiment_labels", sentimentLabel);
    if (dateFrom) params.set("date_from", dateFrom);
    if (dateTo) params.set("date_to", dateTo);
    router.push(`/reviews?${params.toString()}`);
  }

  return (
    <section
      className="rise-in shadow-soft bg-card ring-foreground/5 rounded-3xl p-6 ring-1 md:p-10"
      aria-label={t("dashboard.executiveHero.aria")}
    >
      <div className="flex flex-col gap-8 md:flex-row md:items-start md:justify-between md:gap-12">
        {/* Cevap — büyük, sade, tek cümle. */}
        <div className="min-w-0 flex-1">
          <p className="text-muted-foreground text-sm font-medium">
            {t("dashboard.executiveHero.overallLabel")}
          </p>
          <Headline headline={headline} />
          <p className="text-muted-foreground mt-4 max-w-xl text-base leading-relaxed md:text-lg">
            {t("dashboard.executiveHero.summary.prefix")}{" "}
            <strong className="text-foreground font-semibold tabular-nums">
              {total.toLocaleString(numberLocale)}
            </strong>{" "}
            {t("dashboard.executiveHero.summary.mid1")}{" "}
            <strong className="text-foreground font-semibold tabular-nums">
              {POZITIF.toLocaleString(numberLocale)}
            </strong>{" "}
            {t("dashboard.executiveHero.summary.mid2")}{" "}
            <strong className="text-foreground font-semibold tabular-nums">
              {NEGATIF.toLocaleString(numberLocale)}
            </strong>{" "}
            {t("dashboard.executiveHero.summary.suffix")}
          </p>
          {trend && <TrendPill trend={trend} />}
        </div>

        <div className="flex shrink-0 flex-col items-start md:items-end">
          <BigScore value={result.score} className={SCORE_BUCKET_COLOR[scoreBucket]} />
          <p className="text-muted-foreground mt-0.5 text-sm font-medium">
            {t("dashboard.executiveHero.satisfaction")}
          </p>
          <p className="text-muted-foreground mt-0.5 text-xs">
            {t(`dashboard.executiveHero.scoreBucket.${scoreBucket}`)}
          </p>
          <ScoreExplanation sentiment={sentiment} result={result} />
        </div>
      </div>

      {/* Segmentli memnuniyet çubuğu — tüm denge tek bakışta, her segment
          tıklanabilir (WS5). */}
      <SatisfactionBar
        posPct={posPct}
        notrPct={notrPct}
        negPct={negPct}
        t={t}
        onSegmentClick={handleSegmentClick}
      />

      {/* Aksiyon — tek birincil CTA (F1: SWOT kapısı kaldırıldı). */}
      <div className="mt-7 flex flex-wrap items-center gap-3">
        <Link
          href={headline.band === "fine" ? "/reviews" : "/reviews?sentiment_labels=NEGATIF"}
          className="bg-primary text-primary-foreground hover:bg-primary/90 inline-flex items-center gap-2 rounded-2xl px-5 py-3 text-sm font-semibold transition-colors"
        >
          {headline.band === "fine"
            ? t("dashboard.executiveHero.reviewReviews")
            : t("dashboard.executiveHero.reviewNegative")}
          <ArrowRight className="size-4" aria-hidden />
        </Link>
        {notice}
      </div>
    </section>
  );
}

function ScoreExplanation({
  sentiment,
  result,
}: {
  sentiment: SentimentCounts;
  result: ReturnType<typeof experienceScore>;
}) {
  const { t, locale } = useTranslation();
  const numberLocale = locale === "en" ? "en-US" : "tr-TR";
  const format = (value: number) => value.toLocaleString(numberLocale).replace("-", "−");
  const values = {
    positive: format(sentiment.POZITIF),
    negative: format(sentiment.NEGATIF),
    difference: format(result.difference),
    total: format(sentiment.total),
    x: format(result.x),
    score: formatScoreScale(result, numberLocale),
  };

  return (
    <Popover>
      <PopoverTrigger className="text-primary mt-1 cursor-pointer rounded py-1 text-sm font-medium underline underline-offset-4">
        {t("dashboard.executiveHero.scoreInfo.trigger")}
      </PopoverTrigger>
      <PopoverContent
        align="end"
        className="max-h-[var(--available-height)] w-96 max-w-[calc(100vw-2rem)] overflow-y-auto p-4 leading-relaxed"
      >
        <PopoverTitle>{t("dashboard.executiveHero.scoreInfo.title")}</PopoverTitle>
        <ol className="list-decimal space-y-1 pl-5 tabular-nums">
          <li>{t("dashboard.executiveHero.scoreInfo.subtract", values)}</li>
          <li>{t("dashboard.executiveHero.scoreInfo.divide", values)}</li>
          <li>{t("dashboard.executiveHero.scoreInfo.scale", values)}</li>
        </ol>
        <p className="text-muted-foreground">{t("dashboard.executiveHero.scoreInfo.range")}</p>
        <p>{t("dashboard.executiveHero.scoreInfo.neutral")}</p>
      </PopoverContent>
    </Popover>
  );
}

/** Son 30 gün vs önceki 30 gün memnuniyet değişimi — sakin, aydınlık
 *  rozet. |delta| < 1 puan: "değişmedi". İkonsuz: renk + metin yeter
 *  (ürün sahibi görsel geri bildirimi, Sprint 13). */
function TrendPill({ trend }: { trend: ExecutiveSentimentTrend }) {
  const { t } = useTranslation();
  const delta = trend.delta_points;
  const flat = Math.abs(delta) < 1;
  const up = delta >= 1;
  const cls = flat
    ? "bg-muted text-muted-foreground"
    : up
      ? "bg-emerald-50 text-emerald-700 dark:bg-emerald-950/40 dark:text-emerald-300"
      : "bg-red-50 text-red-700 dark:bg-red-950/40 dark:text-red-300";
  const points = Math.abs(delta).toLocaleString("tr-TR");
  const label = flat
    ? t("dashboard.executiveHero.trend.flat")
    : up
      ? t("dashboard.executiveHero.trend.up", { points })
      : t("dashboard.executiveHero.trend.down", { points });
  return (
    <span
      className={`mt-5 inline-flex items-center rounded-full px-3.5 py-1.5 text-sm font-medium tabular-nums ${cls}`}
    >
      {label}
    </span>
  );
}

/** Büyük Deneyim Skoru (0-100) — açılışta sıfırdan sayar (sakin,
 *  reduced-motion'a saygılı). */
function BigScore({ value, className }: { value: number; className: string }) {
  const counted = useCountUp(Math.max(0, Math.min(100, value)), 900);
  return (
    <span
      className={`text-6xl font-semibold tracking-tight tabular-nums md:text-7xl ${className}`}
      style={{ letterSpacing: "-0.03em" }}
    >
      {Math.round(counted)}
    </span>
  );
}

/** Apple-vari segmentli oran çubuğu: olumlu / nötr / olumsuz tek
 *  satırda. Açılışta soldan dolar. Altında sade lejant.
 *  Sprint 13: Deneyim Dağılımı kartları gibi büyük — segment içinde
 *  yüzde etiketi (dar segmentte gizlenir, lejant zaten taşıyor).
 *  WS5: her segment /reviews'e duyguya göre filtrelenmiş gider —
 *  role="img" (dekoratif) yerine role="group" + her segment kendi
 *  aria-label'ini taşıyan bir <button>. %0 segment odaklanabilir
 *  olmasın diye (0 genişlikli buton = klavye tuzağı) düz <div>
 *  kalır. */
function SatisfactionBar({
  posPct,
  notrPct,
  negPct,
  t,
  onSegmentClick,
}: {
  posPct: number;
  notrPct: number;
  negPct: number;
  t: Translate;
  onSegmentClick: (sentimentLabel: "POZITIF" | "NÖTR" | "NEGATIF") => void;
}) {
  const mounted = useMounted();
  const pctLabel = "text-lg font-semibold tabular-nums md:text-2xl";
  return (
    <div className="mt-8">
      <div
        className="bg-muted flex h-16 w-full overflow-hidden rounded-2xl md:h-20"
        role="group"
        aria-label={t("dashboard.executiveHero.satisfactionBarAria")}
      >
        <SatisfactionSegment
          pct={posPct}
          mounted={mounted}
          className="bg-gradient-to-br from-emerald-600 to-emerald-500 focus-visible:ring-white"
          textClassName="text-white"
          pctLabelClass={pctLabel}
          ariaLabel={t("dashboard.executiveHero.legend.segmentAria", {
            label: t("dashboard.executiveHero.legend.positive"),
            pct: posPct,
          })}
          onClick={() => onSegmentClick("POZITIF")}
        />
        <SatisfactionSegment
          pct={notrPct}
          mounted={mounted}
          className="bg-zinc-300 focus-visible:ring-zinc-700 dark:bg-zinc-600 dark:focus-visible:ring-zinc-100"
          textClassName="text-zinc-700 dark:text-zinc-100"
          pctLabelClass={pctLabel}
          ariaLabel={t("dashboard.executiveHero.legend.segmentAria", {
            label: t("dashboard.executiveHero.legend.neutral"),
            pct: notrPct,
          })}
          onClick={() => onSegmentClick("NÖTR")}
        />
        <SatisfactionSegment
          pct={negPct}
          mounted={mounted}
          className="bg-gradient-to-br from-red-600 to-red-500 focus-visible:ring-white"
          textClassName="text-white"
          pctLabelClass={pctLabel}
          ariaLabel={t("dashboard.executiveHero.legend.segmentAria", {
            label: t("dashboard.executiveHero.legend.negative"),
            pct: negPct,
          })}
          onClick={() => onSegmentClick("NEGATIF")}
        />
      </div>
      <div className="text-muted-foreground mt-3 flex flex-wrap items-center gap-x-5 gap-y-1.5 text-sm">
        <LegendDot
          className="bg-emerald-500"
          label={t("dashboard.executiveHero.legend.positive")}
          pct={posPct}
        />
        <LegendDot
          className="bg-zinc-300 dark:bg-zinc-600"
          label={t("dashboard.executiveHero.legend.neutral")}
          pct={notrPct}
        />
        <LegendDot
          className="bg-red-500"
          label={t("dashboard.executiveHero.legend.negative")}
          pct={negPct}
        />
      </div>
    </div>
  );
}

/** Tek bir SatisfactionBar dilimi. %0 iken düz (odaklanamaz) <div>
 *  kalır — 0 genişlikli bir <button> klavye ile atlanamayan bir
 *  tuzağa dönüşür. focus-visible halkası `ring-inset` ile konteynerin
 *  `overflow-hidden`ı içinde kırpılmadan görünür. */
function SatisfactionSegment({
  pct,
  mounted,
  className,
  textClassName,
  pctLabelClass,
  ariaLabel,
  onClick,
}: {
  pct: number;
  mounted: boolean;
  className: string;
  textClassName: string;
  pctLabelClass: string;
  ariaLabel: string;
  onClick: () => void;
}) {
  const sharedClassName = `flex h-full items-center justify-center overflow-hidden transition-[width] duration-700 [transition-timing-function:var(--motion-ease)] ${className}`;
  const style = { width: mounted ? `${pct}%` : "0%" };

  if (pct <= 0) {
    return <div className={sharedClassName} style={style} aria-hidden />;
  }

  return (
    <button
      type="button"
      onClick={onClick}
      aria-label={ariaLabel}
      className={`${sharedClassName} cursor-pointer hover:brightness-110 focus-visible:ring-2 focus-visible:outline-none focus-visible:ring-inset`}
      style={style}
    >
      {pct >= 8 && <span className={`${pctLabelClass} ${textClassName}`}>%{pct}</span>}
    </button>
  );
}

function LegendDot({ className, label, pct }: { className: string; label: string; pct: number }) {
  return (
    <span className="inline-flex items-center gap-2">
      <span className={`size-2.5 rounded-full ${className}`} aria-hidden />
      <span className="text-foreground/80 font-medium">{label}</span>
      <span className="tabular-nums">%{pct}</span>
    </span>
  );
}
