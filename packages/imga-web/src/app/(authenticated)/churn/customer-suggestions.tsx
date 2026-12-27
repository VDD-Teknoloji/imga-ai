"use client";

import Link from "next/link";
import { Fragment, useState } from "react";
import { ErrorMessage, Loading } from "@/components/intelligence/fields";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { DateField } from "@/components/ui/date-field";
import {
  useAddCandidates,
  useIntelligenceQuery,
  type useIntelligenceUrl,
} from "@/hooks/use-intelligence";
import { toYmd } from "@/hooks/use-period-comparison";
import { buildReviewFilterParams } from "@/hooks/use-reviews";
import { useRoleFlags } from "@/hooks/use-role-flags";
import { useTranslation } from "@/lib/i18n/use-translation";
import type { CustomerCandidates } from "@/lib/intelligence-types";

export function candidateWindow(params: URLSearchParams, today: Date) {
  const start = new Date(today);
  start.setDate(start.getDate() - 29);
  return {
    date_from: params.get("date_from") || toYmd(start),
    date_to: params.get("date_to") || toYmd(today),
  };
}

export function unlinkedArchiveUrl(range: ReturnType<typeof candidateWindow>) {
  const filters = new URLSearchParams({
    ...range,
    journey_stages: "ayrilma",
    without_customer_id: "true",
    include_flagged: "false",
  });
  return `/reviews?${filters}`;
}

/** Archive view of one suggested customer's reviews in the same window and scope. */
export function customerArchiveUrl(
  range: ReturnType<typeof candidateWindow>,
  externalId: string,
  only?: "negative" | "intent",
) {
  const filters = new URLSearchParams({
    ...range,
    customer_external_id: externalId,
    include_flagged: "false",
  });
  if (only === "negative") filters.set("sentiment_labels", "NEGATIF");
  if (only === "intent") filters.set("journey_stages", "ayrilma");
  return `/reviews?${filters}`;
}

type Props = ReturnType<typeof useIntelligenceUrl>;

export function CustomerSuggestions({ params, change }: Props) {
  const { t, locale } = useTranslation();
  const { canWrite } = useRoleFlags();
  const [today] = useState(() => new Date());
  const range = candidateWindow(params, today);
  const { date_from, date_to } = range;
  const filter = buildReviewFilterParams(range);
  const valid = filter.size === 2 && date_from <= date_to;
  filter.set("suggested_only", "true");
  const rawPage = Number(params.get("candidate_page"));
  const page = Number.isSafeInteger(rawPage) && rawPage > 0 ? rawPage : 1;
  const query = useIntelligenceQuery<CustomerCandidates>(
    `/customers/candidates?${filter}&page=${page}&page_size=5`,
    valid,
  );
  const add = useAddCandidates(filter.toString());
  const { data } = query;
  const nf = new Intl.NumberFormat(locale === "tr" ? "tr-TR" : "en-US");
  const dates = new Intl.DateTimeFormat(locale === "tr" ? "tr-TR" : "en-GB", {
    day: "numeric",
    month: "short",
    year: "numeric",
  });
  const period = valid
    ? t("intel.suggestions.period", {
        from: dates.format(new Date(`${date_from}T00:00:00`)),
        to: dates.format(new Date(`${date_to}T00:00:00`)),
      })
    : "";

  function create(id?: string) {
    add.mutate(id ? { external_ids: [id] } : { all: true }, {
      onSuccess: ({ created }) => {
        change({ candidate_page: "", page: "", band: "", search: id && created.length ? id : "" });
      },
    });
  }

  function setDates(from: string, to: string) {
    add.reset();
    change({ date_from: from, date_to: to, candidate_page: "" });
  }

  return (
    <div className="space-y-4">
      <fieldset disabled={add.isPending} className="flex min-w-0 flex-wrap items-end gap-3">
        <legend className="mb-2 text-sm font-medium">{t("intel.suggestions.dates")}</legend>
        <label className="flex flex-col gap-1 text-xs">
          {t("intel.suggestions.from")}
          <DateField
            value={date_from}
            max={date_to}
            onChange={(e) => setDates(e.target.value, date_to)}
          />
        </label>
        <label className="flex flex-col gap-1 text-xs">
          {t("intel.suggestions.to")}
          <DateField
            value={date_to}
            min={date_from}
            onChange={(e) => setDates(date_from, e.target.value)}
          />
        </label>
        {params.has("date_from") || params.has("date_to") ? (
          <Button variant="ghost" size="sm" onClick={() => setDates("", "")}>
            {t("intel.reviews30d")}
          </Button>
        ) : null}
      </fieldset>
      {!valid && (
        <p role="alert" className="text-destructive text-sm">
          {t("intel.suggestions.invalid")}
        </p>
      )}
      <ErrorMessage error={query.error || add.error} />
      {query.isLoading && <Loading />}
      {add.data && (
        <p role="status" className="text-sm">
          {t("intel.suggestions.result", {
            added: nf.format(add.data.created.length),
            skipped: nf.format(add.data.skipped.length),
          })}
        </p>
      )}
      {valid && data && (
        <>
          {data.total === 0 ? (
            <p className="text-muted-foreground text-sm">
              {t("intel.suggestions.empty", { period })}
            </p>
          ) : (
            <Card>
              <CardHeader>
                <CardTitle>
                  <h2 className="text-base">{t("intel.suggestions.title")}</h2>
                </CardTitle>
                <p className="text-muted-foreground">{t("intel.suggestions.description")}</p>
              </CardHeader>
              <CardContent>
                <div className="flex flex-wrap items-center justify-between gap-2 pb-2">
                  <p className="font-medium">
                    {t("intel.suggestions.total", { period, count: nf.format(data.total) })}
                  </p>
                  {canWrite && (
                    <Button size="sm" disabled={add.isPending} onClick={() => create()}>
                      {t("intel.suggestions.all")}
                    </Button>
                  )}
                </div>
                <ul className="divide-y border-t">
                  {data.items.map((row) => (
                    <li
                      key={row.external_id}
                      className="flex flex-wrap items-center justify-between gap-3 py-3"
                    >
                      <div className="min-w-0 flex-1 basis-56">
                        <p className="font-medium wrap-anywhere" dir="auto">
                          {row.external_id}
                        </p>
                        <p className="text-muted-foreground mt-1 leading-relaxed tabular-nums">
                          {[
                            {
                              key: "reviews",
                              count: row.review_count,
                              label: t("intel.suggestions.reviews", {
                                count: nf.format(row.review_count),
                              }),
                              href: customerArchiveUrl(range, row.external_id),
                            },
                            {
                              key: "negative",
                              count: row.negative_count,
                              label: t("intel.suggestions.negative", {
                                count: nf.format(row.negative_count),
                              }),
                              href: customerArchiveUrl(range, row.external_id, "negative"),
                            },
                            {
                              key: "intent",
                              count: row.churn_intent_count,
                              label: t("intel.suggestions.intent", {
                                count: nf.format(row.churn_intent_count),
                              }),
                              href: customerArchiveUrl(range, row.external_id, "intent"),
                            },
                            {
                              key: "last",
                              count: row.review_count,
                              label: t("intel.suggestions.last", {
                                date: dates.format(new Date(row.last_review_date)),
                              }),
                              href: customerArchiveUrl(range, row.external_id),
                            },
                          ].map((item, index) => (
                            <Fragment key={item.key}>
                              {index > 0 && " · "}
                              {item.count > 0 ? (
                                <Link
                                  href={item.href}
                                  prefetch={false}
                                  aria-label={t("intel.suggestions.openAria", {
                                    id: row.external_id,
                                    label: item.label,
                                  })}
                                  className="hover:text-foreground underline decoration-dotted underline-offset-4"
                                >
                                  {item.label}
                                </Link>
                              ) : (
                                item.label
                              )}
                            </Fragment>
                          ))}
                        </p>
                      </div>
                      {canWrite && (
                        <Button
                          size="sm"
                          variant="outline"
                          disabled={add.isPending}
                          aria-label={t("intel.suggestions.addAria", { id: row.external_id })}
                          onClick={() => create(row.external_id)}
                        >
                          {t("intel.suggestions.add")}
                        </Button>
                      )}
                    </li>
                  ))}
                </ul>
              </CardContent>
            </Card>
          )}
          {data.total > 0 && (data.total > data.page_size || page > 1) && (
            <nav
              aria-label={t("intel.suggestions.title")}
              className="flex flex-wrap items-center justify-end gap-3 text-sm"
            >
              <Button
                size="sm"
                variant="outline"
                disabled={add.isPending || page === 1}
                onClick={() =>
                  change({
                    candidate_page:
                      page === 2
                        ? ""
                        : String(Math.min(page - 1, Math.ceil(data.total / data.page_size))),
                  })
                }
              >
                {t("intel.previous")}
              </Button>
              <span>
                {t("intel.suggestions.page", {
                  page: nf.format(page),
                  pages: nf.format(Math.ceil(data.total / data.page_size)),
                })}
              </span>
              <Button
                size="sm"
                variant="outline"
                disabled={add.isPending || page * data.page_size >= data.total}
                onClick={() => change({ candidate_page: String(page + 1) })}
              >
                {t("intel.next")}
              </Button>
            </nav>
          )}
          {data.unlinked_churn_count > 0 && (
            <section className="space-y-1 border-l-2 pl-4 text-sm">
              <h2 className="font-semibold">{t("intel.unlinked.title")}</h2>
              <p>
                {t("intel.unlinked.count", { period, count: nf.format(data.unlinked_churn_count) })}
              </p>
              <p className="text-muted-foreground">{t("intel.unlinked.reason")}</p>
              <Link
                href={unlinkedArchiveUrl(range)}
                prefetch={false}
                className="text-primary inline-block underline underline-offset-4"
              >
                {t("intel.unlinked.archive")}
              </Link>
            </section>
          )}
        </>
      )}
    </div>
  );
}
