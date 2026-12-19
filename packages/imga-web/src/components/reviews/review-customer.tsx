"use client";

import Link from "next/link";

import { useTranslation } from "@/lib/i18n/use-translation";
import type { ReviewCustomer, XPostState } from "@/lib/types";

export function XPostNotice({ state }: { state: XPostState | null }) {
  const { t } = useTranslation();
  if (state !== "not_found" && state !== "unavailable") return null;
  return (
    <span className="text-muted-foreground text-xs">
      {t(state === "not_found" ? "reviews.review.xNotFound" : "reviews.review.xUnavailable")}
    </span>
  );
}

export function ReviewText({
  review,
}: {
  review: Pick<ReviewCustomer, "leading_mentions"> & { text: string };
}) {
  return (
    <>
      {review.leading_mentions?.length > 0 && (
        <span className="text-muted-foreground">{review.leading_mentions.join(" ")} </span>
      )}
      {review.text}
    </>
  );
}

export function customerPill(id: string, handle?: string | null) {
  if (id.startsWith("x-@")) {
    return { key: "reviews.pill.user", value: handle ? `@${handle}` : id.slice(2) };
  }
  return { key: "reviews.pill.customer", value: id };
}

export function ReviewCustomerLinks({
  review,
  listQuery,
  onFilter,
}: {
  review: ReviewCustomer;
  listQuery: string;
  onFilter?: (id: string) => void;
}) {
  const { t, locale } = useTranslation();
  const { author_handle: handle, customer_external_id: id, same_customer_count: count } = review;
  if (!handle && !id) return null;
  const params = new URLSearchParams(listQuery);
  if (id) params.set("customer_external_id", id);
  const countLabel = t(handle ? "reviews.review.sameUser" : "reviews.review.sameCustomer", {
    count: count.toLocaleString(locale),
  });
  return (
    <span className="relative inline-flex max-w-full flex-wrap items-center gap-x-3 gap-y-1 text-xs [overflow-wrap:anywhere]">
      {handle ? (
        <a
          href={`https://x.com/${encodeURIComponent(handle)}`}
          target="_blank"
          rel="noopener noreferrer"
          className="text-foreground font-medium hover:underline"
        >
          @{handle}
        </a>
      ) : (
        t("reviews.pill.customer", { value: id ?? "" })
      )}
      {id &&
        count > 1 &&
        (onFilter ? (
          <button
            type="button"
            onClick={() => onFilter(id)}
            className="text-primary hover:underline"
          >
            {countLabel}
          </button>
        ) : (
          <Link href={`/reviews?${params.toString()}`} className="text-primary hover:underline">
            {countLabel}
          </Link>
        ))}
    </span>
  );
}
