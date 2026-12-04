"use client";

import Link from "next/link";

import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import type { CommerceStats } from "@/hooks/use-commerce-insights";
import { useTranslation } from "@/lib/i18n/use-translation";

const kindLabels = new Map([
  ["questions", "analyze.trendyol.questions"],
  ["claims", "analyze.trendyol.claims"],
  ["reviews", "insights.commerce.kind.reviews"],
  ["other", "insights.commerce.kind.other"],
]);

export function CommerceStatsContent({ stats }: { stats: CommerceStats }) {
  const { t, locale } = useTranslation();
  const count = (n: number) => n.toLocaleString(locale);
  const share = (n: number) =>
    t("insights.commerce.share", { part: count(n), total: count(stats.total) });
  const cards = [
    {
      label: t("insights.commerce.total"),
      value: count(stats.total),
      note: t("insights.commerce.previous", { count: count(stats.previous_total) }),
    },
    { label: t("insights.commerce.negative"), value: share(stats.negative) },
    { label: t("insights.commerce.withProduct"), value: share(stats.with_product) },
  ];

  return (
    <>
      <div className="grid gap-3 sm:grid-cols-3">
        {cards.map(({ label, value, note }) => (
          <Card key={label}>
            <CardContent>
              <dl className="space-y-1">
                <dt className="text-muted-foreground text-sm">{label}</dt>
                <dd className="text-xl font-semibold tabular-nums">{value}</dd>
                {note && <dd className="text-muted-foreground text-sm">{note}</dd>}
              </dl>
            </CardContent>
          </Card>
        ))}
      </div>
      {stats.total === 0 ? (
        <p className="text-muted-foreground text-sm" role="status">
          {t("insights.commerce.noCandidates")}
        </p>
      ) : (
        <div className="grid items-start gap-4 lg:grid-cols-2">
          {stats.with_product > 0 && (
            <BreakdownTable
              title={t("insights.commerce.products")}
              dimension={t("dimensions.productLine")}
              showNegative
              rows={stats.by_product.map(({ product, count, negative }) => ({
                label: product,
                count,
                negative,
                // The archive filter reads this parameter as a comma-separated list.
                href: product.includes(",")
                  ? undefined
                  : `/reviews?${new URLSearchParams({ product_lines: product })}`,
              }))}
            />
          )}
          <BreakdownTable
            title={t("insights.commerce.categories")}
            dimension={t("insights.tabs.category")}
            showNegative
            rows={stats.by_category.map(({ code, count, negative }) => ({
              label: code,
              count,
              negative,
            }))}
          />
          <BreakdownTable
            title={t("insights.commerce.channels")}
            dimension={t("dimensions.channel")}
            rows={stats.by_channel.map(({ channel, count }) => ({ label: channel, count }))}
          />
          <BreakdownTable
            title={t("insights.commerce.kinds")}
            dimension={t("insights.commerce.kind")}
            rows={stats.by_kind.map(({ kind, count }) => {
              const key = kindLabels.get(kind);
              return { label: key ? t(key) : kind, count };
            })}
          />
        </div>
      )}
    </>
  );
}

interface BreakdownRow {
  label: string;
  count: number;
  negative?: number;
  href?: string;
}

function BreakdownTable({
  title,
  dimension,
  rows,
  showNegative,
}: {
  title: string;
  dimension: string;
  rows: BreakdownRow[];
  showNegative?: boolean;
}) {
  const { t, locale } = useTranslation();
  return (
    <Card className="min-w-0">
      <CardHeader>
        <CardTitle>
          <h2>{title}</h2>
        </CardTitle>
      </CardHeader>
      <CardContent>
        {rows.length === 0 ? (
          <p className="text-muted-foreground">{t("insights.state.noData")}</p>
        ) : (
          <Table aria-label={title}>
            <TableHeader>
              <TableRow>
                <TableHead scope="col">{dimension}</TableHead>
                <TableHead scope="col" className="text-right">
                  {t("insights.commerce.total")}
                </TableHead>
                {showNegative && (
                  <TableHead scope="col" className="text-right">
                    {t("insights.commerce.negative")}
                  </TableHead>
                )}
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.map(({ label, count, negative, href }) => (
                <TableRow key={href ?? label}>
                  <TableCell className="break-words whitespace-normal">
                    {href ? (
                      <Link className="text-primary underline underline-offset-4" href={href}>
                        {label}
                      </Link>
                    ) : (
                      label
                    )}
                  </TableCell>
                  <TableCell className="text-right tabular-nums">
                    {count.toLocaleString(locale)}
                  </TableCell>
                  {showNegative && negative !== undefined && (
                    <TableCell className="text-right tabular-nums">
                      {t("insights.commerce.share", {
                        part: negative.toLocaleString(locale),
                        total: count.toLocaleString(locale),
                      })}
                    </TableCell>
                  )}
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </CardContent>
    </Card>
  );
}
