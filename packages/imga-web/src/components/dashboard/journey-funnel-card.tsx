"use client";

import Link from "next/link";
import { useState } from "react";
import { toast } from "sonner";

import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import type { JourneyDistribution } from "@/hooks/use-journey";
import { useReanalyzeAllReviews } from "@/hooks/use-reanalyze";
import { useRoleFlags } from "@/hooks/use-role-flags";
import { useTranslation } from "@/lib/i18n/use-translation";
import { JOURNEY_STAGES, journeyReviewsHref, type JourneyDistributionFilters } from "@/lib/journey";

interface Props {
  data: JourneyDistribution | undefined;
  isLoading: boolean;
  filters: JourneyDistributionFilters;
  description?: string;
}

export function JourneyFunnelCard({ data, isLoading, filters, description }: Props) {
  const { t, locale } = useTranslation();
  if (isLoading || !data) {
    return <Skeleton className="h-64 w-full rounded-3xl" />;
  }

  const numberLocale = locale === "en" ? "en-US" : "tr-TR";
  const heading = t("dashboard.journey.title");
  const rows = JOURNEY_STAGES.map((code) => {
    const row = data.stages.find((s) => s.stage === code);
    return { code, total: row?.total ?? 0, negatif: row?.negatif ?? 0 };
  });
  const max = Math.max(1, ...rows.map((row) => row.total));

  return (
    <section
      aria-label={heading}
      className="bg-card text-card-foreground rounded-3xl border p-5 shadow-sm md:p-6"
    >
      <header className="mb-3 space-y-1">
        <h2 className="text-base font-semibold">{heading}</h2>
        <p className="text-muted-foreground text-sm">{t("dashboard.journey.intro")}</p>
        {description && <p className="text-muted-foreground text-xs">{description}</p>}
      </header>
      <ol aria-label={heading}>
        {rows.map(({ code, total, negatif }) => {
          const label = t(`dashboard.journey.stage.${code}`);
          const reviews = t(
            total === 1 ? "dashboard.journey.reviewOne" : "dashboard.journey.reviews",
            {
              n: total.toLocaleString(numberLocale),
            },
          );
          const negative = t("dashboard.journey.negative", {
            n: negatif.toLocaleString(numberLocale),
          });
          return (
            <li
              key={code}
              className={`relative -mx-2 rounded-lg px-2 py-2.5 text-sm ${total ? "hover:bg-muted/40" : "text-muted-foreground"}`}
            >
              <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
                <span>
                  {total ? (
                    <Link
                      href={journeyReviewsHref(code, filters)}
                      className="font-medium after:absolute after:inset-0 after:rounded-lg hover:underline"
                    >
                      {label}
                      <span className="sr-only"> {reviews}</span>
                    </Link>
                  ) : (
                    <span className="font-medium">{label}</span>
                  )}
                  <span className="text-muted-foreground">
                    {" "}
                    — {t(`dashboard.journey.meaning.${code}`)}
                  </span>
                </span>
                <span className="tabular-nums">
                  <span aria-hidden={total > 0} className="font-medium">
                    {reviews}
                  </span>
                  {" · "}
                  {total ? (
                    <Link
                      href={journeyReviewsHref(code, filters, true)}
                      className="text-sentiment-negative relative underline underline-offset-4 hover:opacity-80"
                    >
                      <span className="sr-only">{label} </span>
                      {negative}
                    </Link>
                  ) : (
                    negative
                  )}
                </span>
              </div>
              <div aria-hidden className="bg-muted mt-1.5 h-2 overflow-hidden rounded-full">
                <div className="bg-primary/40 h-full" style={{ width: `${(total / max) * 100}%` }}>
                  <div
                    className="bg-sentiment-negative h-full"
                    style={{ width: `${total ? (negatif / total) * 100 : 0}%` }}
                  />
                </div>
              </div>
            </li>
          );
        })}
      </ol>
      {data.atanmamis.total > 0 && (
        <UnassignedNote
          noteText={t(
            data.atanmamis.total === 1
              ? "dashboard.journey.unassignedOne"
              : "dashboard.journey.unassignedNote",
            {
              count: data.atanmamis.total.toLocaleString(numberLocale),
            },
          )}
          href={journeyReviewsHref("atanmamis", filters)}
        />
      )}
    </section>
  );
}

/** experience-breakdown-cards.tsx#UnassignedNote ile aynı desen:
 *  yönetici tüm yorumları yeniden analiz edebilir, diğer roller
 *  atanmamış satırları listede açar. */
function UnassignedNote({ noteText, href }: { noteText: string; href: string }) {
  const { t } = useTranslation();
  const { isAdmin } = useRoleFlags();
  const reanalyzeAll = useReanalyzeAllReviews();
  const [confirmOpen, setConfirmOpen] = useState(false);

  function handleConfirm() {
    reanalyzeAll.mutate(undefined, {
      onSuccess: () => {
        toast.success(t("dashboard.experience.reanalyzeQueued"));
        setConfirmOpen(false);
      },
      onError: () => toast.error(t("dashboard.experience.reanalyzeFailed")),
    });
  }

  return (
    <p className="text-muted-foreground mt-3 flex flex-wrap items-center gap-x-1.5 gap-y-1 text-xs">
      <Link href={href} className="underline-offset-4 hover:underline">
        {noteText}
      </Link>
      {isAdmin ? (
        <>
          <Button
            type="button"
            variant="link"
            className="h-auto p-0 text-xs"
            onClick={() => setConfirmOpen(true)}
            disabled={reanalyzeAll.isPending}
          >
            {t("dashboard.experience.reanalyzeCta")}
          </Button>
          <AlertDialog open={confirmOpen} onOpenChange={setConfirmOpen}>
            <AlertDialogContent>
              <AlertDialogHeader>
                <AlertDialogTitle>{t("dashboard.experience.reanalyzeCta")}</AlertDialogTitle>
                <AlertDialogDescription>
                  {t("dashboard.experience.reanalyzeConfirm")}
                </AlertDialogDescription>
              </AlertDialogHeader>
              <AlertDialogFooter>
                <AlertDialogCancel disabled={reanalyzeAll.isPending}>
                  {t("common.cancel")}
                </AlertDialogCancel>
                <AlertDialogAction onClick={handleConfirm} disabled={reanalyzeAll.isPending}>
                  {t("dashboard.experience.reanalyzeCta")}
                </AlertDialogAction>
              </AlertDialogFooter>
            </AlertDialogContent>
          </AlertDialog>
        </>
      ) : null}
    </p>
  );
}
