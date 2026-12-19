import { Loader2 } from "lucide-react";
import type { ReactNode } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  expertError,
  useCategoryExplanation,
  type CategoryExplanation,
} from "@/hooks/use-category-expert";
import { useTranslation } from "@/lib/i18n/use-translation";

export function ExplanationCard({
  result,
  correction,
}: {
  result: CategoryExplanation;
  correction?: ReactNode;
}) {
  const { t, locale } = useTranslation();
  return (
    <div className="bg-muted/30 space-y-3 rounded-xl border p-4 text-sm [overflow-wrap:anywhere]">
      <div className="flex flex-wrap items-center gap-2">
        <Badge variant={result.verdict === "supported" ? "default" : "outline"}>
          {t(`expert.verdict.${result.verdict}`)}
        </Badge>
        <time className="text-muted-foreground text-xs" dateTime={result.created_at}>
          {new Date(result.created_at).toLocaleString(locale, {
            dateStyle: "medium",
            timeStyle: "short",
          })}
        </time>
      </div>
      <p lang="tr" className="leading-relaxed whitespace-pre-line">
        {result.explanation}
      </p>
      {result.quotes.length > 0 && (
        <ul className="border-primary/40 space-y-1 border-l-2 pl-3">
          {result.quotes.map((quote, index) => (
            <li key={index} dir="auto">
              “{quote}”
            </li>
          ))}
        </ul>
      )}
      {result.alternative && (
        <p>
          <span className="text-muted-foreground">{t("expert.alternative")}</span>{" "}
          <strong>{result.alternative.label}</strong> · {result.alternative.reason}
        </p>
      )}
      {result.verdict === "better_fit" && result.suggested_category && (
        <div className="flex flex-wrap items-center gap-2">
          <span>{t("expert.suggestion")}</span>
          <strong>{result.suggested_label ?? result.suggested_category}</strong>
          {correction}
        </div>
      )}
    </div>
  );
}

export function ReviewCategoryExpert({
  reviewId,
  correction,
  children,
}: {
  reviewId: string;
  correction: ReactNode;
  children: ReactNode;
}) {
  const { t, locale } = useTranslation();
  const request = useCategoryExplanation(reviewId);
  const refresh = request.isSuccess || request.variables === true;
  return (
    <div className="col-span-full space-y-3">
      <div className="flex flex-wrap items-center gap-3">
        {children}
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={request.isPending}
          onClick={() => request.mutate(refresh)}
        >
          {request.isPending && <Loader2 className="animate-spin" aria-hidden />}
          {t(request.isPending ? "assistant.asking" : refresh ? "expert.refresh" : "expert.ask")}
        </Button>
      </div>
      {request.error && (
        <p role="alert" className="text-destructive text-sm">
          {expertError(request.error, locale, t) ?? t("assistant.error")}
        </p>
      )}
      <div aria-live="polite">
        {request.data && <ExplanationCard result={request.data} correction={correction} />}
      </div>
    </div>
  );
}
