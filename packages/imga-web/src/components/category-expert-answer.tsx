import Link from "next/link";

import { ExplanationCard } from "@/components/reviews/category-explanation";
import type { AssistantScope } from "@/hooks/use-assistant";
import type { ExpertEvidence } from "@/hooks/use-category-expert";
import { useTranslation } from "@/lib/i18n/use-translation";

export function CategoryExpertAnswer({
  evidence,
  answer,
  scope,
  nf,
}: {
  evidence: ExpertEvidence;
  answer: string;
  scope: AssistantScope;
  nf: Intl.NumberFormat;
}) {
  const { t, locale } = useTranslation();
  if (evidence.kind === "category_explanation") {
    return (
      <>
        <ExplanationCard result={evidence.explanation} />
        <Link
          className="text-primary inline-block text-sm underline"
          href={`/reviews/${evidence.review_id}`}
        >
          {t("assistant.openReview")} #{evidence.review_id.slice(0, 8)}
        </Link>
      </>
    );
  }
  const summary = <p className="text-sm leading-relaxed [overflow-wrap:anywhere]">{answer}</p>;
  if (!("rows" in evidence) || !evidence.rows.length) return summary;
  const sentiment = evidence.kind === "category_sentiment";
  const columns = sentiment
    ? [
        t("reviews.sentiment.pozitif"),
        t("reviews.sentiment.notr"),
        t("reviews.sentiment.negatif"),
        t("assistant.negativeShare"),
      ]
    : [t("expert.customers"), t("expert.unattributed")];
  const percent = new Intl.NumberFormat(locale, { style: "percent", maximumFractionDigits: 2 });
  return (
    <>
      {summary}
      <table className="bg-card w-full table-fixed text-sm [overflow-wrap:anywhere] max-sm:block">
        <caption className="pb-2 text-left font-medium max-sm:block max-sm:px-3 max-sm:pt-2">
          {t(sentiment ? "expert.sentiment" : "expert.churn")}
          <span className="text-muted-foreground ml-2 inline-block text-xs font-normal">
            {scope.current.from} – {scope.current.to}
          </span>
        </caption>
        <thead className="bg-muted text-muted-foreground text-xs max-sm:sr-only">
          <tr>
            <th className="w-1/3 p-2 text-left" scope="col">
              {t("reviews.detail.category")}
            </th>
            {columns.map((column) => (
              <th className="p-2 text-right" key={column} scope="col">
                {column}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="max-sm:block">
          {evidence.rows.map((row) => {
            const cells =
              "positive" in row
                ? [
                    nf.format(row.positive),
                    nf.format(row.neutral),
                    nf.format(row.negative),
                    percent.format(row.negative_share / 100),
                  ]
                : [nf.format(row.customers), nf.format(row.unattributed)];
            return (
              <tr
                key={row.code}
                className="border-b max-sm:grid max-sm:grid-cols-2 max-sm:gap-2 max-sm:p-3"
              >
                <th scope="row" className="col-span-full text-left font-medium sm:p-2">
                  {row.label}
                </th>
                {cells.map((value, index) => (
                  <td key={columns[index]} className="tabular-nums sm:p-2 sm:text-right">
                    <span className="text-muted-foreground block text-xs sm:hidden" aria-hidden>
                      {columns[index]}
                    </span>
                    {value}
                  </td>
                ))}
              </tr>
            );
          })}
        </tbody>
      </table>
    </>
  );
}
