"use client";

import Link from "next/link";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import {
  type CommerceFinding,
  type CommerceReport,
  useCreateCommerceAction,
} from "@/hooks/use-commerce-insights";
import { useRoleFlags } from "@/hooks/use-role-flags";
import type { Locale } from "@/lib/i18n/config";
import { useTranslation } from "@/lib/i18n/use-translation";
import { localizePlaceholders, maskPii } from "@/lib/pii-mask";

function presentText(text: string, locale: Locale) {
  return localizePlaceholders(maskPii(text), locale);
}

function reportDate(value: string, locale: Locale) {
  return new Date(value).toLocaleDateString(locale, { dateStyle: "medium", timeZone: "UTC" });
}

export function CommerceReportContent({ report }: { report: CommerceReport | null }) {
  const { t, locale } = useTranslation();
  if (!report) {
    return <p className="text-muted-foreground text-sm">{t("insights.commerce.noReport")}</p>;
  }
  return (
    <div className="space-y-4">
      <p dir="auto" className="text-sm leading-relaxed wrap-break-word">
        {presentText(report.summary, locale)}
      </p>
      <ul className="text-muted-foreground flex flex-wrap gap-x-4 gap-y-1 text-xs">
        <li>
          {t("insights.commerce.report.coverage", {
            start: reportDate(report.period.start, locale),
            end: reportDate(report.period.end, locale),
            count: report.review_count.toLocaleString(locale),
            sample: report.sample_count.toLocaleString(locale),
          })}
        </li>
        <li>
          <time dateTime={report.generated_at}>
            {t("insights.commerce.report.generated", {
              date: reportDate(report.generated_at, locale),
            })}
          </time>
        </li>
        <li>{t("insights.commerce.report.model", { model: report.model_label })}</li>
      </ul>
      {report.findings.map((finding, index) => {
        const key = `commerce-${report.id}-${index}`;
        return <FindingCard key={key} finding={finding} idempotencyKey={key} />;
      })}
    </div>
  );
}

function FindingCard({
  finding,
  idempotencyKey,
}: {
  finding: CommerceFinding;
  idempotencyKey: string;
}) {
  const { t, locale } = useTranslation();
  const { canWrite } = useRoleFlags();
  const action = useCreateCommerceAction(idempotencyKey);

  function convert() {
    if (!canWrite || action.isPending || action.isSuccess) return;
    const quotes = finding.evidence.slice(0, 2).map(({ quote }) => `- ${maskPii(quote)}`);
    action.mutate({
      title: maskPii(finding.title).slice(0, 256),
      description: maskPii(finding.suggested_action || finding.description),
      rationale: [maskPii(finding.description), ...quotes].join("\n"),
      priority: finding.priority,
    });
  }

  return (
    <Card>
      <CardContent className="space-y-4">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <h3 dir="auto" className="min-w-0 font-semibold wrap-break-word">
            {presentText(finding.title, locale)}
          </h3>
          <div className="flex flex-wrap gap-1.5">
            <Badge variant="secondary">{t(`insights.commerce.priority.${finding.priority}`)}</Badge>
            <Badge variant="outline">{t(`insights.commerce.effect.${finding.effect}`)}</Badge>
          </div>
        </div>
        <p dir="auto" className="text-sm leading-relaxed wrap-break-word">
          {presentText(finding.description, locale)}
        </p>
        {finding.products.length > 0 && (
          <ul className="flex flex-wrap gap-1.5">
            {[...new Set(finding.products)].map((product) => (
              <li key={product} className="max-w-full min-w-0">
                <Badge variant="secondary" className="h-auto max-w-full whitespace-normal">
                  <span dir="auto" className="min-w-0 wrap-break-word">
                    {presentText(product, locale)}
                  </span>
                </Badge>
              </li>
            ))}
          </ul>
        )}
        <div>
          <h4 className="mb-1 font-medium">{t("dashboard.rootCauseCards.suggestion")}</h4>
          <p dir="auto" className="text-sm leading-relaxed wrap-break-word">
            {presentText(finding.suggested_action, locale)}
          </p>
        </div>
        <div>
          <h4 className="mb-2 font-medium">{t("insights.commerce.report.evidence")}</h4>
          {finding.evidence.length === 0 ? (
            <p className="text-muted-foreground text-sm">
              {t("insights.commerce.report.noEvidence")}
            </p>
          ) : (
            <ul className="space-y-3">
              {finding.evidence.map(({ review_id, quote, channel, date }) => (
                <li key={review_id} className="border-l-2 pl-3">
                  <blockquote dir="auto" className="text-sm leading-relaxed wrap-break-word">
                    {presentText(quote, locale)}
                  </blockquote>
                  <div className="text-muted-foreground mt-1 flex flex-wrap gap-x-2 text-xs">
                    <time dateTime={date}>{reportDate(date, locale)}</time>
                    {channel && <span>{presentText(channel, locale)}</span>}
                    <Link
                      className="text-primary underline underline-offset-4"
                      href={`/reviews/${encodeURIComponent(review_id)}`}
                    >
                      {t("insights.commerce.report.openRecord")}
                    </Link>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </div>
        {canWrite && (
          <div className="space-y-1">
            {action.isSuccess ? (
              <Link
                href="/action-items"
                className="text-primary text-sm underline underline-offset-4"
              >
                {t("rootCause.convert.done")}
              </Link>
            ) : (
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={action.isPending}
                onClick={convert}
              >
                {t("rootCause.convert.button")}
              </Button>
            )}
            {action.isError && (
              <p role="alert" className="text-destructive text-sm">
                {t("rootCause.convert.error")}
              </p>
            )}
          </div>
        )}
      </CardContent>
    </Card>
  );
}
