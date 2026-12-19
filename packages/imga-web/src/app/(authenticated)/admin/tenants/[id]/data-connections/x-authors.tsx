"use client";

import { useQueryClient } from "@tanstack/react-query";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";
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
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  currentAuthorCount,
  isBackfillActive,
  normalizeXHandle,
  useXAuthorReviews,
  useXBackfill,
  xAuthorKey,
  type AuthorAction,
} from "@/hooks/use-x-authors";
import { useTranslation } from "@/lib/i18n/use-translation";

export function XAuthorVisibilityCard({ tenantId }: { tenantId: string }) {
  const { t } = useTranslation();
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const client = useQueryClient();
  const [handle, setHandle] = useState(() => normalizeXHandle(params.get("handle")));
  const [draft, setDraft] = useState(handle);
  useEffect(() => {
    const next = normalizeXHandle(params.get("handle"));
    // INTENT: Mirror the applied preview on back/forward navigation.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setHandle(next);
    setDraft(next);
  }, [params]);

  function apply(next: string) {
    setDraft(next);
    if (next === handle) {
      void client.invalidateQueries({ queryKey: xAuthorKey(tenantId, handle) });
      return;
    }
    setHandle(next);
    const query = new URLSearchParams(params.toString());
    if (next) query.set("handle", next);
    else query.delete("handle");
    const qs = query.toString();
    router.push(qs ? `${pathname}?${qs}` : pathname, { scroll: false });
  }
  const normalized = normalizeXHandle(draft);
  return (
    <article className="bg-card min-w-0 space-y-4 rounded-lg border p-4 md:p-5">
      <h2 className="font-semibold">{t("admin.x.visibility.title")}</h2>
      <p className="text-muted-foreground text-sm">{t("admin.x.visibility.help")}</p>
      <form
        className="space-y-2"
        onSubmit={(event) => {
          event.preventDefault();
          if (normalized) apply(normalized);
        }}
      >
        <Label htmlFor="x-handle">{t("admin.x.visibility.label")}</Label>
        <Input
          id="x-handle"
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          maxLength={65}
          required
          autoComplete="off"
          spellCheck={false}
          aria-invalid={Boolean(draft && !normalized)}
        />
        {draft && !normalized && (
          <p className="text-destructive text-xs">{t("admin.x.visibility.invalid")}</p>
        )}
        <div className="flex flex-wrap gap-2">
          <Button type="submit" variant="outline" disabled={!normalized}>
            {t("admin.x.visibility.preview")}
          </Button>
          {handle && (
            <Button type="button" variant="ghost" onClick={() => apply("")}>
              {t("admin.x.visibility.clear")}
            </Button>
          )}
        </div>
      </form>
      {handle && normalized === handle && (
        <AuthorPreview key={handle} tenantId={tenantId} handle={handle} />
      )}
    </article>
  );
}

function AuthorPreview({ tenantId, handle }: { tenantId: string; handle: string }) {
  const { t, locale } = useTranslation();
  const { preview, change } = useXAuthorReviews(tenantId, handle);
  const [pending, setPending] = useState<AuthorAction | null>(null);
  if (preview.isError)
    return (
      <p role="alert" className="text-destructive text-sm">
        {t("admin.x.visibility.loadError")}
      </p>
    );
  if (!preview.data)
    return (
      <p role="status" className="text-sm">
        {t("common.loading")}
      </p>
    );
  const { items, count } = preview.data;
  const busy = change.isPending || preview.isFetching;
  function confirm() {
    if (!pending || busy) return;
    change.mutate(pending, {
      onSuccess: ({ count, linked_tickets, customer_account_exists }) => {
        toast.success(
          t(
            pending.action === "hide" ? "admin.x.visibility.hidden" : "admin.x.visibility.restored",
            {
              count,
              handle,
              tickets: linked_tickets,
            },
          ),
          pending.action === "hide" && customer_account_exists
            ? { description: t("admin.x.visibility.customerAccount") }
            : undefined,
        );
      },
      onError: (error) => {
        const current = currentAuthorCount(error);
        toast.error(
          current === null
            ? t("admin.x.visibility.changeError")
            : t("admin.x.visibility.conflict", { count: current }),
        );
      },
      onSettled: () => setPending(null),
    });
  }
  return (
    <div className="space-y-3">
      <p role="status" className="text-sm font-medium [overflow-wrap:anywhere]">
        {t("admin.x.visibility.count", { handle, count })}
      </p>
      {preview.data.customer_account_exists && (
        <p className="text-muted-foreground text-sm">{t("admin.x.visibility.customerAccount")}</p>
      )}
      {count > items.length && (
        <p className="text-muted-foreground text-xs">
          {t("admin.x.visibility.previewLimit", { shown: items.length })}
        </p>
      )}
      {items.length > 0 && (
        <ul className="max-h-72 divide-y overflow-y-auto rounded border px-3">
          {items.map((item) => (
            <li key={item.id} className="space-y-1 py-2 text-sm [overflow-wrap:anywhere]">
              <div className="text-muted-foreground flex flex-wrap items-center gap-x-2 text-xs">
                <time dateTime={item.date}>{new Date(item.date).toLocaleDateString(locale)}</time>
                {item.has_ticket && <span>{t("admin.x.visibility.ticket")}</span>}
                {item.source_url && (
                  <a
                    href={item.source_url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="text-primary underline"
                  >
                    {t("admin.x.visibility.open")}
                  </a>
                )}
              </div>
              <p>{item.text}</p>
            </li>
          ))}
        </ul>
      )}
      <div className="flex flex-wrap gap-2">
        <Button
          type="button"
          variant="destructive"
          disabled={busy || count === 0}
          onClick={() => setPending({ action: "hide", count })}
        >
          {t("admin.x.visibility.hide")}
        </Button>
        <Button
          type="button"
          variant="outline"
          disabled={busy}
          onClick={() => setPending({ action: "restore" })}
        >
          {t("admin.x.visibility.restore")}
        </Button>
      </div>
      {pending && (
        <AlertDialog
          open
          onOpenChange={(open) => {
            if (!open && !change.isPending) setPending(null);
          }}
        >
          <AlertDialogContent>
            <AlertDialogHeader>
              <AlertDialogTitle>
                {pending.action === "hide"
                  ? t("admin.x.visibility.confirmHide", { handle, count: pending.count })
                  : t("admin.x.visibility.confirmRestore", { handle })}
              </AlertDialogTitle>
              <AlertDialogDescription>{t("admin.x.visibility.help")}</AlertDialogDescription>
            </AlertDialogHeader>
            <AlertDialogFooter>
              <AlertDialogCancel disabled={change.isPending}>
                {t("common.cancel")}
              </AlertDialogCancel>
              <AlertDialogAction
                disabled={busy}
                onClick={confirm}
                variant={pending.action === "hide" ? "destructive" : "default"}
              >
                {t(
                  pending.action === "hide"
                    ? "admin.x.visibility.hide"
                    : "admin.x.visibility.restore",
                )}
              </AlertDialogAction>
            </AlertDialogFooter>
          </AlertDialogContent>
        </AlertDialog>
      )}
    </div>
  );
}

export function XBackfillCard({ tenantId }: { tenantId: string }) {
  const { t, locale } = useTranslation();
  const [retryUnresolved, setRetryUnresolved] = useState(false);
  const { latest, start } = useXBackfill(tenantId);
  const run = latest.data;
  const totals = ["checked", "resolved", "unresolved", "failed"] as const;
  // Older runs only recorded the total. Don't imply that both reasons had zero posts.
  const counters =
    run && run.not_found + run.unavailable === run.unresolved
      ? ([...totals, "not_found", "unavailable"] as const)
      : totals;
  const disabled = start.isPending || latest.isPending || latest.isError || isBackfillActive(run);
  return (
    <article className="bg-card min-w-0 space-y-4 rounded-lg border p-4 md:p-5">
      <h2 className="font-semibold">{t("admin.x.backfill.title")}</h2>
      <p className="text-muted-foreground text-sm">{t("admin.x.backfill.help")}</p>
      <div aria-live="polite" className="space-y-2 text-sm">
        {latest.isPending && <p>{t("common.loading")}</p>}
        {latest.isError && (
          <p className="text-destructive">
            {t("admin.x.backfill.loadError")}
            <Button type="button" variant="link" onClick={() => void latest.refetch()}>
              {t("common.retry")}
            </Button>
          </p>
        )}
        {run === null && !latest.isError && <p>{t("admin.x.backfill.empty")}</p>}
        {run && (
          <>
            <p>
              {t(`admin.x.backfill.state.${run.status}`)} ·{" "}
              <time dateTime={run.updated_at}>
                {new Date(run.updated_at).toLocaleString(locale)}
              </time>
            </p>
            <dl className="grid grid-cols-2 gap-2">
              {counters.map((field) => (
                <div key={field}>
                  <dt className="text-muted-foreground">{t(`admin.x.backfill.${field}`)}</dt>
                  <dd className="font-medium tabular-nums">{run[field].toLocaleString(locale)}</dd>
                </div>
              ))}
            </dl>
          </>
        )}
      </div>
      <label className="flex items-center gap-2 text-sm">
        <input
          type="checkbox"
          className="accent-primary"
          checked={retryUnresolved}
          disabled={disabled}
          onChange={(event) => setRetryUnresolved(event.target.checked)}
        />
        {t("admin.x.backfill.retryUnresolved")}
      </label>
      <Button
        type="button"
        disabled={disabled}
        onClick={() =>
          start.mutate(retryUnresolved, {
            onSuccess: () => setRetryUnresolved(false),
            onError: () => toast.error(t("admin.x.backfill.startError")),
          })
        }
      >
        {t("admin.x.backfill.start")}
      </Button>
    </article>
  );
}
