"use client";

import { useTranslation } from "@/lib/i18n/use-translation";
import type { XImportMeta } from "@/lib/types";
import { formatXImportSummary } from "@/lib/x-import";

export function XImportSummary({ meta }: { meta: XImportMeta }) {
  const { locale, t } = useTranslation();
  return (
    <div className="space-y-1 text-sm font-normal [overflow-wrap:anywhere] whitespace-normal">
      <p>{formatXImportSummary(meta, locale, t)}</p>
      <details className="text-muted-foreground text-xs">
        <summary className="cursor-pointer">{t("analyze.twitter.queryPreview")}</summary>
        <p className="mt-1">
          {meta.period_days && <>{t(`analyze.twitter.period.${meta.period_days}`)} · </>}
          {t("analyze.twitter.queryInfo", {
            provider: meta.provider,
            endpoint: meta.endpoint,
            start: new Date(meta.start_time).toLocaleString(locale),
            requested: meta.requested.toLocaleString(locale),
            limit: meta.read_limit.toLocaleString(locale),
            pages: meta.pages.toLocaleString(locale),
          })}
        </p>
        <code>{meta.query}</code>
      </details>
    </div>
  );
}
