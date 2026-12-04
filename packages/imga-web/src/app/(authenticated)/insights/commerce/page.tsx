"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";

import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  commerceErrorCode,
  type CommerceDays,
  type CommerceLens,
  useCommerceInsights,
  useGenerateCommerceInsights,
} from "@/hooks/use-commerce-insights";
import { useRoleFlags } from "@/hooks/use-role-flags";
import { useAuthStore } from "@/lib/auth-store";
import { useTranslation } from "@/lib/i18n/use-translation";

import { CommerceReportContent } from "./commerce-report";
import { CommerceStatsContent } from "./commerce-stats";

const periods = [30, 90, 180, 365] as const satisfies readonly CommerceDays[];

function readDays(value: string | null): CommerceDays {
  return periods.find((days) => String(days) === value) ?? 90;
}

export default function CommercePage() {
  const { t } = useTranslation();
  return (
    <Suspense
      fallback={
        <p role="status" className="p-6">
          {t("common.loading")}
        </p>
      }
    >
      <CommercePageInner />
    </Suspense>
  );
}

function CommercePageInner() {
  const { t } = useTranslation();
  const tenantId = useAuthStore((state) => state.activeContext?.tenant_id);
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const urlLens = params.get("lens") === "sales" ? "sales" : "returns";
  const urlDays = readDays(params.get("days"));
  const [lens, setLens] = useState<CommerceLens>(() => urlLens);
  const [days, setDays] = useState<CommerceDays>(() => urlDays);

  useEffect(() => {
    // Mirror browser history into the controlled tabs and period selector.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setLens(urlLens);
    setDays(urlDays);
  }, [urlLens, urlDays]);

  function select(nextLens: CommerceLens, nextDays: CommerceDays) {
    setLens(nextLens);
    setDays(nextDays);
    const next = new URLSearchParams(params.toString());
    if (nextLens === "returns") next.delete("lens");
    else next.set("lens", nextLens);
    if (nextDays === 90) next.delete("days");
    else next.set("days", String(nextDays));
    const query = next.toString();
    router.push(query ? `${pathname}?${query}` : pathname, { scroll: false });
  }

  return (
    <main className="mx-auto w-full max-w-6xl space-y-6 px-4 py-6 md:px-8 md:py-10">
      <header className="space-y-1.5">
        <h1 className="text-2xl font-semibold tracking-tight md:text-3xl">
          {t("shell.nav.commerceInsights")}
        </h1>
        <p className="text-muted-foreground text-sm">{t("insights.commerce.scope")}</p>
      </header>
      {tenantId ? (
        <Tabs
          value={lens}
          onValueChange={(value) => select(value === "sales" ? "sales" : "returns", days)}
        >
          <div className="flex flex-wrap items-center justify-between gap-3">
            <TabsList aria-label={t("insights.commerce.lens")}>
              <TabsTrigger value="returns">{t("insights.commerce.returns")}</TabsTrigger>
              <TabsTrigger value="sales">{t("insights.commerce.sales")}</TabsTrigger>
            </TabsList>
            <label className="flex items-center gap-2 text-sm font-medium">
              {t("insights.commerce.period")}
              <select
                className="bg-background rounded-md border px-2 py-1.5"
                value={days}
                onChange={(event) => select(lens, readDays(event.target.value))}
              >
                {periods.map((n) => (
                  <option key={n} value={n}>
                    {t("insights.commerce.days", { n })}
                  </option>
                ))}
              </select>
            </label>
          </div>
          <TabsContent value={lens} className="mt-3">
            <CommerceResults key={`${tenantId}-${lens}-${days}`} lens={lens} days={days} />
          </TabsContent>
        </Tabs>
      ) : (
        <p className="text-muted-foreground text-sm">{t("insights.commerce.selectTenant")}</p>
      )}
    </main>
  );
}

function CommerceResults({ lens, days }: { lens: CommerceLens; days: CommerceDays }) {
  const { t } = useTranslation();
  const { canWrite } = useRoleFlags();
  const query = useCommerceInsights(lens, days);
  const generate = useGenerateCommerceInsights(lens, days);
  const data = query.data;

  function errorText(error: unknown, fallback: string) {
    const code = commerceErrorCode(error);
    return t(code ? `insights.commerce.errors.${code}` : fallback);
  }

  return (
    <div className="space-y-6">
      {query.isError && (
        <div className="flex flex-wrap items-center gap-3" role="alert">
          <p>{errorText(query.error, "insights.commerce.loadFailed")}</p>
          <Button
            variant="outline"
            disabled={query.isFetching}
            onClick={() => void query.refetch()}
          >
            {t("common.retry")}
          </Button>
        </div>
      )}
      {query.isPending && <p role="status">{t("common.loading")}</p>}
      {data && (
        <>
          <CommerceStatsContent stats={data.stats} />
          <section aria-labelledby="commerce-report-heading" className="space-y-4 border-t pt-6">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <h2 id="commerce-report-heading" className="text-xl font-semibold">
                {t("insights.commerce.report")}
              </h2>
              {canWrite && (
                <Button
                  disabled={generate.isPending || data.stats.total === 0}
                  onClick={() => generate.mutate()}
                >
                  {t(data.report ? "insights.commerce.refresh" : "insights.commerce.generate")}
                </Button>
              )}
            </div>
            {generate.isPending && <p role="status">{t("insights.commerce.generating")}</p>}
            {generate.error && (
              <p role="alert">{errorText(generate.error, "insights.commerce.generateFailed")}</p>
            )}
            <CommerceReportContent key={data.report?.id} report={data.report} />
          </section>
        </>
      )}
    </div>
  );
}
