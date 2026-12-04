"use client";

import { useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  useStartTrendyolImport,
  useUploadTrendyolReviews,
  type TrendyolKind,
} from "@/hooks/use-trendyol-import";
import { useTranslation } from "@/lib/i18n/use-translation";

import { TrendyolError } from "./trendyol-error";

export const kinds: TrendyolKind[] = ["questions", "claims"];
export const periods = [30, 90, 180, 365];

export interface ImportSelection {
  days: number;
  selected: TrendyolKind[];
}

export function ImportForms({
  connected,
  onStart,
  days,
  selected,
  onSelect,
}: {
  connected: boolean;
  onStart: (id: string) => void;
  onSelect: (selection: ImportSelection) => void;
} & ImportSelection) {
  const { t } = useTranslation();
  const start = useStartTrendyolImport();
  const upload = useUploadTrendyolReviews();
  const [file, setFile] = useState<File | null>(null);
  const busy = start.isPending || upload.isPending;
  const badFile =
    file !== null &&
    (!/\.(csv|xlsx)$/i.test(file.name) || file.size > 5 * 1024 * 1024 || file.size === 0);

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!connected || busy || !selected.length) return;
    start.mutate(
      { kinds: selected, lookback_days: days, auto_create_tickets: false },
      { onSuccess: ({ job_id }) => onStart(job_id) },
    );
  }

  function submitFile(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!connected || busy || !file || badFile) return;
    upload.mutate(file, { onSuccess: ({ job_id }) => onStart(job_id) });
  }

  return (
    <>
      <Card>
        <CardHeader>
          <CardTitle>
            <h2>{t("analyze.trendyol.fetchTitle")}</h2>
          </CardTitle>
          <CardDescription>{t("analyze.trendyol.fetchHelp")}</CardDescription>
        </CardHeader>
        <CardContent>
          <form onSubmit={submit} className="space-y-4">
            <fieldset disabled={!connected || busy} className="space-y-2">
              <legend className="mb-2 font-medium">{t("analyze.trendyol.kinds")}</legend>
              {kinds.map((kind) => (
                <Label key={kind} className="w-fit leading-normal">
                  <input
                    type="checkbox"
                    className="accent-primary size-4"
                    checked={selected.includes(kind)}
                    onChange={(event) =>
                      onSelect({
                        days,
                        selected: event.target.checked
                          ? [...selected, kind]
                          : selected.filter((item) => item !== kind),
                      })
                    }
                  />
                  {t(`analyze.trendyol.${kind}`)}
                </Label>
              ))}
            </fieldset>
            <div className="space-y-1.5">
              <Label htmlFor="trendyol-period">{t("analyze.trendyol.period")}</Label>
              <select
                id="trendyol-period"
                className="border-input bg-background rounded-lg border px-2.5 py-1.5 text-sm"
                value={days}
                disabled={!connected || busy}
                onChange={(event) => onSelect({ days: Number(event.target.value), selected })}
              >
                {periods.map((n) => (
                  <option key={n} value={n}>
                    {t("analyze.trendyol.days", { n })}
                  </option>
                ))}
              </select>
            </div>
            {start.isError && <TrendyolError error={start.error} />}
            <Button type="submit" disabled={!connected || busy || selected.length === 0}>
              {t(start.isPending ? "analyze.trendyol.starting" : "analyze.trendyol.start")}
            </Button>
          </form>
        </CardContent>
      </Card>
      <Card>
        <CardHeader>
          <CardTitle>
            <h2>{t("analyze.trendyol.fileTitle")}</h2>
          </CardTitle>
          <CardDescription id="trendyol-file-help">
            {t("analyze.trendyol.fileHelp")}
          </CardDescription>
        </CardHeader>
        <CardContent>
          <form onSubmit={submitFile} className="space-y-3">
            <p className="text-muted-foreground text-sm">{t("analyze.trendyol.noReviewsApi")}</p>
            <Label htmlFor="trendyol-file">{t("analyze.trendyol.fileLabel")}</Label>
            <Input
              id="trendyol-file"
              type="file"
              accept=".csv,.xlsx"
              disabled={!connected || busy}
              aria-describedby="trendyol-file-help"
              aria-invalid={badFile}
              onChange={(event) => {
                setFile(event.target.files?.[0] ?? null);
                upload.reset();
              }}
            />
            {(badFile || upload.isError) && (
              <TrendyolError error={badFile ? "trendyol_bad_file" : upload.error} />
            )}
            <Button type="submit" disabled={!connected || busy || !file || badFile}>
              {t(upload.isPending ? "analyze.trendyol.uploading" : "analyze.trendyol.upload")}
            </Button>
          </form>
        </CardContent>
      </Card>
    </>
  );
}
