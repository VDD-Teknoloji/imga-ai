"use client";

import { ChevronLeft, ShoppingBag } from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";

import { RequireRole } from "@/components/auth/require-role";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { useTrendyolConnection, useTrendyolPageScope } from "@/hooks/use-trendyol-import";
import { useTranslation } from "@/lib/i18n/use-translation";

import { ConnectionCard } from "./connection-card";
import { ImportForms, kinds, periods, type ImportSelection } from "./import-forms";
import { ProgressCard, RecentRuns } from "./run-cards";
import { TrendyolError } from "./trendyol-error";

function readSelection(days: string | null, selected: string | null): ImportSelection {
  const period = Number(days);
  return {
    days: periods.includes(period) ? period : 90,
    selected:
      selected === null ? kinds : kinds.filter((kind) => selected.split(",").includes(kind)),
  };
}

function TrendyolImport({ tenantId }: { tenantId: string }) {
  const { t } = useTranslation();
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const connection = useTrendyolConnection();
  const urlJob = params.get("job") || null;
  const urlDays = params.get("days");
  const urlKinds = params.get("kinds");
  const [job, setJob] = useState(() => ({ id: urlJob, submitted: false }));
  const [selection, setSelection] = useState(() => readSelection(urlDays, urlKinds));

  useEffect(() => {
    // INTENT: restore the URL selection on back, forward and shared links.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setJob((current) => (current.id === urlJob ? current : { id: urlJob, submitted: false }));
  }, [urlJob]);

  useEffect(() => {
    // INTENT: keep the period and record selection in sync with browser history.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setSelection(readSelection(urlDays, urlKinds));
  }, [urlDays, urlKinds]);

  function navigate(id: string | null, options: ImportSelection, replace = false) {
    const next = new URLSearchParams(params.toString());
    if (id) next.set("job", id);
    else next.delete("job");
    if (options.days === 90) next.delete("days");
    else next.set("days", String(options.days));
    if (options.selected.length === kinds.length) next.delete("kinds");
    else next.set("kinds", options.selected.join(","));
    const url = next.size ? `${pathname}?${next.toString()}` : pathname;
    if (replace) router.replace(url, { scroll: false });
    else router.push(url, { scroll: false });
  }

  function selectJob(id: string | null, submitted = false) {
    setJob({ id, submitted });
    navigate(id, selection, id === null);
  }

  return (
    <main className="mx-auto w-full max-w-3xl min-w-0 space-y-6 px-4 py-8">
      <header className="space-y-2">
        <Link
          href="/analyze/upload"
          className="text-muted-foreground hover:text-foreground inline-flex items-center gap-1 text-sm"
        >
          <ChevronLeft className="size-4" aria-hidden /> {t("analyze.twitter.back")}
        </Link>
        <h1 className="flex items-center gap-2.5 text-2xl font-semibold">
          <ShoppingBag className="size-6 shrink-0" aria-hidden />
          {t("analyze.trendyol.title")}
        </h1>
        <p className="text-muted-foreground text-sm">{t("analyze.trendyol.subtitle")}</p>
      </header>
      {connection.isError && (
        <div className="space-y-2">
          <TrendyolError error={connection.error} />
          <Button variant="outline" onClick={() => void connection.refetch()}>
            {t("analyze.trendyol.retry")}
          </Button>
        </div>
      )}
      {connection.isPending && (
        <Skeleton className="h-28 w-full" aria-label={t("analyze.trendyol.loading")} />
      )}
      {connection.data && <ConnectionCard connection={connection.data} />}
      {job.id ? (
        <ProgressCard
          key={job.id}
          tenantId={tenantId}
          jobId={job.id}
          justStarted={job.submitted}
          onClear={() => selectJob(null)}
        />
      ) : (
        <ImportForms
          key={connection.data?.seller_id}
          {...selection}
          onSelect={(next) => {
            setSelection(next);
            navigate(null, next);
          }}
          connected={connection.data?.connected === true}
          onStart={(id) => selectJob(id, true)}
        />
      )}
      <RecentRuns onSelect={(id) => selectJob(id)} />
    </main>
  );
}

function TenantPage() {
  const { tenantId, resetting } = useTrendyolPageScope();
  const { t } = useTranslation();
  return (
    <RequireRole level="write">
      {resetting ? (
        <Skeleton className="mx-auto h-48 w-full max-w-3xl" />
      ) : tenantId ? (
        <TrendyolImport key={tenantId} tenantId={tenantId} />
      ) : (
        <p className="p-4">{t("analyze.trendyol.selectTenant")}</p>
      )}
    </RequireRole>
  );
}

export default function TrendyolPage() {
  return (
    <Suspense fallback={<Skeleton className="mx-auto h-48 w-full max-w-3xl" />}>
      <TenantPage />
    </Suspense>
  );
}
