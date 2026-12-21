"use client";

// Sprint 13.2 — veri kalitesi koçu (A2), ClassificationQualityChip'in
// yerini alır.
//
// Eski sürüm 'belirsiz' KATEGORİ oranına bakıyordu (sınıflandırmanın
// kategoriye düşme başarısı). Bu kart farklı bir sinyale bakar: kalite
// bayraklı (boş/anlamsız/kopya/konu dışı) yorumların GİRDİ kalitesi — kök neden
// analizlerinin isabetini doğrudan etkileyen taraf.

import Link from "next/link";
import { ArrowRight, MessageCircleQuestion, ShieldAlert, ShieldCheck } from "lucide-react";

import { Skeleton } from "@/components/ui/skeleton";
import { useReviewSummary } from "@/hooks/use-review-summary";
import { useTranslation } from "@/lib/i18n/use-translation";

interface Props {
  questionCount: number;
  includeFlagged: boolean;
  dateFrom?: string;
  dateTo?: string;
}

const CARD_CLASS =
  "rise-in shadow-soft bg-card ring-foreground/5 rounded-3xl p-5 break-words ring-1";

export function DataQualityCoach({ questionCount, includeFlagged, dateFrom, dateTo }: Props) {
  const { t, locale } = useTranslation();
  const numberLocale = locale === "en" ? "en-US" : "tr-TR";
  // Girdi kalitesi için DataSourceStrip ile aynı filtresiz dönem özeti gerekir.
  // Yalnız soru sayısı sayfadaki kalite seçimine uyar.
  const {
    data: summary,
    isLoading,
    isError,
  } = useReviewSummary({
    date_from: dateFrom,
    date_to: dateTo,
  });

  if (isLoading) {
    return <Skeleton className="h-24 w-full rounded-3xl" />;
  }
  // Hata da boş de sessizce gizlenir — bu kartlar bir uyarı değil, ikinci
  // dereceden bir koç; sayfanın geri kalanını bloklamaya değmez.
  if (isError || !summary || summary.total === 0) {
    return null;
  }

  const { quality, total } = summary;
  const flaggedCount =
    quality.duplicate + quality.empty + quality.meaningless + (quality.off_topic ?? 0);
  const flaggedPct = Math.round((flaggedCount / total) * 100);

  return (
    <>
      {flaggedPct < 5 ? (
        // Sessizlik kuralı: kalite zaten iyiyse (< %5 bayraklı) uyarı tonunda
        // bir kart yerine tek sakin cümle — tablo yok, kırmızı yok.
        <section className={CARD_CLASS} aria-label={t("dashboard.dataQuality.aria")}>
          <p className="text-muted-foreground flex items-center gap-1.5 text-sm font-medium">
            <ShieldCheck
              className="size-4 shrink-0 text-emerald-600 dark:text-emerald-400"
              aria-hidden
            />
            {t("dashboard.dataQuality.good")}
          </p>
        </section>
      ) : (
        <section className={CARD_CLASS} aria-label={t("dashboard.dataQuality.aria")}>
          <p className="flex items-center gap-1.5 text-sm font-semibold">
            <ShieldAlert
              className="size-4 shrink-0 text-amber-600 dark:text-amber-400"
              aria-hidden
            />
            {t("dashboard.dataQuality.flaggedShare", {
              pct: flaggedPct,
              count: flaggedCount.toLocaleString(numberLocale),
            })}
          </p>
          <p className="text-muted-foreground mt-1 text-sm leading-relaxed">
            {t("dashboard.dataQuality.hint")}
          </p>
          <p className="text-muted-foreground mt-1 text-sm leading-relaxed">
            {t("dashboard.dataQuality.excluded")}
          </p>
          <Link
            href={ctaHref(dateFrom, dateTo)}
            className="text-primary hover:text-primary/80 mt-3 inline-flex items-center gap-1.5 text-sm font-semibold transition-colors"
          >
            {t("dashboard.dataQuality.cta")}
            <ArrowRight className="size-4" aria-hidden />
          </Link>
        </section>
      )}

      {questionCount > 0 && (
        <section className={CARD_CLASS} aria-label={t("dashboard.dataQuality.questionsAria")}>
          <p className="flex items-center gap-1.5 text-sm font-semibold">
            <MessageCircleQuestion className="text-primary size-4 shrink-0" aria-hidden />
            {t("dashboard.dataQuality.questionCount", {
              n: questionCount.toLocaleString(numberLocale),
            })}
          </p>
          <Link
            href={ctaHref(dateFrom, dateTo, "question", includeFlagged)}
            className="text-primary hover:text-primary/80 mt-3 inline-flex items-center gap-1.5 text-sm font-semibold transition-colors"
          >
            {t("dashboard.dataQuality.questionsCta")}
            <ArrowRight className="size-4" aria-hidden />
          </Link>
        </section>
      )}
    </>
  );
}

/** RootCauseCards'ın evidenceHref'iyle aynı desen: sayfanın aktif dönemi
 *  varsa (date_from/date_to) /reviews'e taşınır. */
function ctaHref(
  dateFrom: string | undefined,
  dateTo: string | undefined,
  contentType?: string,
  includeFlagged = true,
): string {
  const params = new URLSearchParams();
  if (dateFrom) params.set("date_from", dateFrom);
  if (dateTo) params.set("date_to", dateTo);
  if (contentType) params.set("content_types", contentType);
  if (!includeFlagged) params.set("include_flagged", "false");
  const qs = params.toString();
  return qs ? `/reviews?${qs}` : "/reviews";
}
