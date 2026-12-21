"use client";

import { ChevronDown } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";

import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  batchMove,
  canRemoveBatch,
  useAdminBatches,
  type AdminBatch,
  type BatchAction,
} from "@/hooks/use-admin-batches";
import { useTranslation } from "@/lib/i18n/use-translation";

export function BatchesCard({ tenantId }: { tenantId: string }) {
  const { t, locale } = useTranslation();
  const { list, change } = useAdminBatches(tenantId);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const batches = list.data ?? [];
  const selected = batches.find((batch) => batch.id === selectedId);
  const busy = change.isPending || list.isFetching || list.isError;

  function submit(input: BatchAction) {
    if (busy) return;
    change.mutate(input, {
      onSuccess: ({ removed, moved, restored }) => {
        toast.success(
          input.action === "restore"
            ? t("admin.batches.restored", { restored })
            : t("admin.batches.removed", { removed, moved }),
        );
      },
      onError: () => toast.error(t("admin.batches.changeError")),
      onSettled: () => setSelectedId(null),
    });
  }

  return (
    <article className="bg-card min-w-0 space-y-4 rounded-lg border p-4 md:p-5">
      <h2 className="font-semibold">{t("admin.batches.title")}</h2>
      {list.isPending && <p role="status">{t("common.loading")}</p>}
      {list.isError && (
        <p role="alert" className="text-destructive text-sm">
          {t("admin.batches.loadError")}
          <Button variant="link" onClick={() => void list.refetch()}>
            {t("common.retry")}
          </Button>
        </p>
      )}
      {list.isSuccess && !batches.length && (
        <p className="text-muted-foreground text-sm">{t("admin.batches.empty")}</p>
      )}
      {batches.length > 0 && (
        <ul className="max-h-96 divide-y overflow-y-auto text-sm">
          {batches.map((batch) => (
            <li key={batch.id} className="flex flex-wrap items-center gap-3 py-3">
              <div className="min-w-0 grow basis-52">
                <p className="font-medium [overflow-wrap:anywhere]">{batch.file_name}</p>
                <p className="text-muted-foreground text-xs">
                  {t("analyze.upload.rowCount", { n: batch.total_rows.toLocaleString(locale) })} ·{" "}
                  <time dateTime={batch.created_at}>
                    {new Date(batch.created_at).toLocaleString(locale)}
                  </time>
                </p>
              </div>
              <Badge variant={batch.deleted_at ? "secondary" : "outline"}>
                {t(
                  batch.deleted_at
                    ? "admin.batches.deleted"
                    : `analyze.upload.status.${batch.status}`,
                )}
              </Badge>
              {batch.deleted_at ? (
                <Button
                  variant="outline"
                  size="sm"
                  disabled={busy}
                  onClick={() => submit({ action: "restore", id: batch.id })}
                >
                  {t("admin.batches.restore")}
                </Button>
              ) : (
                <Button
                  variant="outline"
                  size="sm"
                  className="text-destructive"
                  disabled={busy || !canRemoveBatch(batch)}
                  onClick={() => setSelectedId(batch.id)}
                >
                  {t("admin.batches.remove")}
                </Button>
              )}
            </li>
          ))}
        </ul>
      )}
      {selected && canRemoveBatch(selected) && (
        <RemoveDialog
          batch={selected}
          targets={batches.filter((batch) => batch.id !== selected.id && canRemoveBatch(batch))}
          busy={busy}
          onCancel={() => {
            if (!change.isPending) setSelectedId(null);
          }}
          onConfirm={submit}
        />
      )}
    </article>
  );
}

function RemoveDialog({
  batch,
  targets,
  busy,
  onCancel,
  onConfirm,
}: {
  batch: AdminBatch;
  targets: AdminBatch[];
  busy: boolean;
  onCancel: () => void;
  onConfirm: (input: BatchAction) => void;
}) {
  const { t, locale } = useTranslation();
  const [moving, setMoving] = useState(false);
  const [date, setDate] = useState("");
  const [target, setTarget] = useState("");
  const move = moving ? batchMove(date, target, targets) : undefined;

  return (
    <AlertDialog
      open
      onOpenChange={(open) => {
        if (!open) onCancel();
      }}
    >
      <AlertDialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-md">
        <AlertDialogHeader>
          <AlertDialogTitle className="leading-snug [overflow-wrap:anywhere]">
            {t("admin.batches.confirm", {
              count: batch.total_rows.toLocaleString(locale),
              file: batch.file_name,
            })}
          </AlertDialogTitle>
          <AlertDialogDescription>{t("admin.batches.help")}</AlertDialogDescription>
        </AlertDialogHeader>
        {(targets.length > 0 || moving) && (
          <div className="min-w-0 space-y-3">
            <button
              type="button"
              aria-expanded={moving}
              disabled={busy}
              onClick={() => setMoving(!moving)}
              className="hover:text-primary flex items-center gap-1 text-left font-medium"
            >
              <ChevronDown aria-hidden className={moving ? "size-4" : "size-4 -rotate-90"} />
              {t("admin.batches.move")}
            </button>
            {moving && (
              <fieldset disabled={busy} className="grid min-w-0 gap-2">
                <Label htmlFor="move-from">{t("admin.batches.from")}</Label>
                <Input
                  id="move-from"
                  type="date"
                  value={date}
                  onChange={(event) => setDate(event.target.value)}
                  required
                />
                <Label htmlFor="move-into">{t("admin.batches.into")}</Label>
                <select
                  id="move-into"
                  className="border-input bg-background h-8 w-full min-w-0 rounded-lg border px-2"
                  value={target}
                  onChange={(event) => setTarget(event.target.value)}
                  required
                >
                  <option value="">{t("admin.batches.choose")}</option>
                  {targets.map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.file_name} · {new Date(item.created_at).toLocaleString(locale)}
                    </option>
                  ))}
                </select>
                <p className="text-muted-foreground text-xs">{t("admin.batches.moveHelp")}</p>
              </fieldset>
            )}
          </div>
        )}
        <AlertDialogFooter>
          <AlertDialogCancel>{t("common.cancel")}</AlertDialogCancel>
          <AlertDialogAction
            disabled={busy || move === null}
            onClick={() => {
              if (move !== null) onConfirm({ action: "remove", id: batch.id, move });
            }}
          >
            {t("admin.batches.remove")}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
