"use client";

import { useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useRef } from "react";
import { toast } from "sonner";

import { Badge } from "@/components/ui/badge";
import { Button, buttonVariants } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  isPermanentTrendyolJobError,
  isTrendyolTerminal,
  trendyolErrorCode,
  trendyolKeys,
  useTrendyolJob,
  useTrendyolRuns,
  type TrendyolJob,
} from "@/hooks/use-trendyol-import";
import { ApiError } from "@/lib/api-client";
import { useTranslation } from "@/lib/i18n/use-translation";

import { TrendyolError } from "./trendyol-error";

interface ProgressProps {
  jobId: string;
  tenantId: string;
  justStarted: boolean;
  onClear: () => void;
}

function importNotice(run: TrendyolJob, t: ReturnType<typeof useTranslation>["t"]) {
  const details: string[] = [];
  for (const kind of ["questions", "claims"] as const) {
    const reason = run.stats?.errors?.[kind];
    if (!reason) continue;
    details.push(t(`analyze.trendyol.partial.${kind}`));
    const code = trendyolErrorCode(reason);
    if (code) details.push(t(`analyze.trendyol.error.${code}`));
  }
  if (run.stats?.truncated) details.push(t("analyze.trendyol.truncated"));
  if (run.partial && details.length === 0) return t("analyze.trendyol.partial");
  return details.join(" ");
}

export function ProgressCard({ jobId, tenantId, justStarted, onClear }: ProgressProps) {
  const { t, locale } = useTranslation();
  const router = useRouter();
  const client = useQueryClient();
  const query = useTrendyolJob(jobId);
  const job = query.data;
  const notice = job ? importNotice(job, t) : "";
  const wasActive = useRef(justStarted);
  const handled = useRef(false);
  const responseStatus = query.error instanceof ApiError ? query.error.status : 0;
  const missing = responseStatus === 404;
  const permanentError = isPermanentTrendyolJobError(query.error);

  useEffect(() => {
    if (!job || permanentError || handled.current) return;
    if (!isTrendyolTerminal(job.status)) {
      // A history entry can reopen with a cached active status after the run has finished.
      if (query.isFetchedAfterMount) wasActive.current = true;
      return;
    }
    handled.current = true;
    void client.invalidateQueries({ queryKey: trendyolKeys.connection(tenantId) });
    void client.invalidateQueries({ queryKey: trendyolKeys.runs(tenantId) });
    if (job.status === "done" && job.batch_job_id && wasActive.current) {
      void client.invalidateQueries({ queryKey: ["batch-active"] });
      void client.invalidateQueries({ queryKey: ["batch-history"] });
      const delivered = t("analyze.trendyol.delivered");
      if (notice) toast.warning(delivered, { description: notice, duration: 12_000 });
      else toast.success(delivered);
      router.push("/analyze/upload");
    }
  }, [job, notice, permanentError, query.isFetchedAfterMount, client, router, t, tenantId]);

  return (
    <Card>
      <CardHeader>
        <CardTitle>
          <h2>{t("analyze.trendyol.progress")}</h2>
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-3">
        {missing ? (
          <p role="alert">{t("analyze.trendyol.notFound")}</p>
        ) : permanentError ? (
          <TrendyolError error={query.error} />
        ) : (
          <>
            {query.isError && <p role="alert">{t("analyze.trendyol.pollError")}</p>}
            {query.isPending && <p role="status">{t("analyze.trendyol.loading")}</p>}
            {job && (
              <>
                <p role="status" className="font-medium">
                  {t(`analyze.trendyol.status.${job.status}`)}
                </p>
                {!isTrendyolTerminal(job.status) && (
                  <div
                    role="progressbar"
                    aria-label={t("analyze.trendyol.progress")}
                    className="bg-muted h-2 overflow-hidden rounded-full"
                  >
                    <div className="bg-primary h-full w-1/3 motion-safe:animate-[progress-slide_1.2s_ease-in-out_infinite]" />
                  </div>
                )}
                <dl className="grid grid-cols-2 gap-x-4 gap-y-2 text-sm">
                  {(
                    [
                      ["questions", job.fetched.questions],
                      ["claims", job.fetched.claims],
                      ["newCount", job.new_count],
                      ["skippedCount", job.skipped_existing_count],
                    ] as const
                  ).map(([label, count]) => (
                    <div key={label}>
                      <dt className="text-muted-foreground">{t(`analyze.trendyol.${label}`)}</dt>
                      <dd className="font-medium tabular-nums">{count.toLocaleString(locale)}</dd>
                    </div>
                  ))}
                </dl>
                {notice && <p role="status">{notice}</p>}
                {job.status === "failed" && <TrendyolError error={job.error_code} />}
                {job.status === "empty" && <p>{t("analyze.trendyol.error.no_new_records")}</p>}
                {job.status === "done" && job.batch_job_id && (
                  <Link className={buttonVariants()} href="/analyze/upload">
                    {t("analyze.trendyol.continue")}
                  </Link>
                )}
              </>
            )}
          </>
        )}
        {(permanentError || (job && isTrendyolTerminal(job.status))) && (
          <Button variant="outline" onClick={onClear}>
            {t("analyze.trendyol.newImport")}
          </Button>
        )}
      </CardContent>
    </Card>
  );
}

export function RecentRuns({ onSelect }: { onSelect: (id: string) => void }) {
  const { t, locale } = useTranslation();
  const runs = useTrendyolRuns();

  return (
    <Card>
      <CardHeader>
        <CardTitle>
          <h2>{t("analyze.trendyol.runs")}</h2>
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-2">
        {runs.isError && (
          <>
            <TrendyolError error={runs.error} />
            <Button variant="outline" onClick={() => void runs.refetch()}>
              {t("analyze.trendyol.retry")}
            </Button>
          </>
        )}
        {runs.isPending && <p role="status">{t("analyze.trendyol.loading")}</p>}
        {runs.data?.length === 0 && (
          <p className="text-muted-foreground">{t("analyze.trendyol.noRuns")}</p>
        )}
        {runs.data && runs.data.length > 0 && (
          <ul className="divide-y">
            {runs.data.map((run) => {
              const notice = importNotice(run, t);
              return (
                <li
                  key={run.job_id}
                  className="flex flex-wrap items-center justify-between gap-2 py-2"
                >
                  <button
                    type="button"
                    className="text-primary text-left text-sm underline underline-offset-4"
                    onClick={() => onSelect(run.job_id)}
                  >
                    {t(`analyze.trendyol.trigger.${run.trigger}`)}
                    {run.started_at && (
                      <>
                        {" "}
                        ·{" "}
                        <time dateTime={run.started_at}>
                          {new Date(run.started_at).toLocaleString(locale)}
                        </time>
                      </>
                    )}
                  </button>
                  <Badge variant="secondary">{t(`analyze.trendyol.status.${run.status}`)}</Badge>
                  <span className="text-muted-foreground text-xs">
                    {t("analyze.trendyol.runCount", { n: run.new_count })}
                  </span>
                  {notice && <p className="w-full text-sm">{notice}</p>}
                  {run.status === "failed" && (
                    <p className="w-full text-sm">
                      {t(
                        `analyze.trendyol.error.${trendyolErrorCode(run.error_code) ?? "unknown"}`,
                      )}
                    </p>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </CardContent>
    </Card>
  );
}
