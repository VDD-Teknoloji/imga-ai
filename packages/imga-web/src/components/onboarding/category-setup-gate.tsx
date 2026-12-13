"use client";

// İlk analiz öncesi kategori kurulumu.
//
// Kurulum `pending` iken kurumun batch'leri sunucuda bekler. Kurum
// yöneticisi burada bekleyen veriden üretilen öneriyi görür; seçtiğini
// uygular ya da varsayılan kategorilerle devam eder. İki yol da kararı
// yazar ve bekleyen analizi başlatır. Öneri üretilemese bile
// "varsayılanla devam" her zaman açıktır: bu kapı analizi kilitlemez.

import { usePathname } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { AlertTriangle, Layers, Loader2, RefreshCw } from "lucide-react";
import { toast } from "sonner";

import {
  CategorySuggestionList,
  useCategorySuggestionSelection,
} from "@/components/onboarding/category-suggestion-selection";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  apiErrorMessage,
  useApplyCategories,
  useCategorySetup,
  useDecideCategorySetup,
  useSuggestCategories,
} from "@/hooks/use-onboarding";
import { ApiError } from "@/lib/api-client";
import { useTranslation } from "@/lib/i18n/use-translation";

/** Bu iş kategori onayı bekliyor mu? Tek doğruluk kaynağı sunucunun
 *  `pending_batches` listesidir. */
export function useAwaitingCategorySetup(jobId: string | null): boolean {
  const setup = useCategorySetup();
  if (!jobId || setup.data?.status !== "pending") return false;
  return setup.data.pending_batches.some((b) => b.job_id === jobId);
}

export function CategorySetupGate({ onDecided }: { onDecided?: () => void }) {
  const { t } = useTranslation();
  const setup = useCategorySetup();
  const suggest = useSuggestCategories();
  const apply = useApplyCategories();
  const decide = useDecideCategorySetup();
  const selection = useCategorySuggestionSelection();
  const { load, reset } = selection;

  const [suggestError, setSuggestError] = useState<string | null>(null);
  const [decideError, setDecideError] = useState<string | null>(null);
  // Öneriler yazıldı ama karar isteği düştüyse ikinci denemede yeniden
  // uygulanmaz (aynı kodlar "zaten var" hatası verirdi).
  const [applied, setApplied] = useState(false);

  const canDecide = setup.data?.can_decide === true;
  const { mutateAsync: requestSuggestion } = suggest;
  // Bekleme durumu burada tutulur: useMutation gözlemcisi yeniden
  // bağlanınca (StrictMode'un çift mount'u) hem mutate()'e verilen
  // geri çağrılar hem de isPending bayrağı kopuyor; promise kopmuyor.
  const [suggesting, setSuggesting] = useState(false);
  const latestRequest = useRef(0);

  const runSuggest = useCallback(() => {
    const requestId = ++latestRequest.current;
    setSuggestError(null);
    setSuggesting(true);
    reset();
    requestSuggestion({})
      .then(
        (data) => {
          if (requestId === latestRequest.current) load(data);
        },
        (err: unknown) => {
          if (requestId !== latestRequest.current) return;
          if (err instanceof ApiError && err.status === 412) {
            setSuggestError(t("settings.taxonomies.aiSuggest.noCredentials"));
          } else if (err instanceof ApiError && err.status === 503) {
            setSuggestError(t("settings.taxonomies.aiSuggest.providerUnavailable"));
          } else {
            setSuggestError(apiErrorMessage(err, t("settings.taxonomies.aiSuggest.suggestFailed")));
          }
        },
      )
      .finally(() => {
        if (requestId === latestRequest.current) setSuggesting(false);
      });
  }, [load, reset, requestSuggestion, t]);

  // Öneri bir kez kendiliğinden istenir; ref, StrictMode'un çift
  // effect çağrısında ikinci (ücretli) LLM isteğini engeller.
  const requested = useRef(false);
  useEffect(() => {
    if (!canDecide || requested.current) return;
    requested.current = true;
    runSuggest();
  }, [canDecide, runSuggest]);

  function finish(outcome: "applied" | "skipped") {
    setDecideError(null);
    decide.mutate(
      { outcome },
      {
        onSuccess: () => {
          toast.success(t("settings.categorySetup.started"));
          onDecided?.();
        },
        onError: (err) =>
          setDecideError(apiErrorMessage(err, t("settings.categorySetup.decideFailed"))),
      },
    );
  }

  function onApplyAndStart() {
    if (applied) {
      finish("applied");
      return;
    }
    const body = selection.buildApplyBody();
    if (!body) return;
    apply.mutate(body, {
      onSuccess: () => {
        setApplied(true);
        finish("applied");
      },
      onError: selection.handleApplyError,
    });
  }

  if (setup.isLoading) {
    return (
      <div className="text-muted-foreground flex items-center gap-2 py-6 text-sm">
        <Loader2 className="size-4 animate-spin" aria-hidden />
        {t("settings.categorySetup.loading")}
      </div>
    );
  }

  if (!canDecide) {
    return (
      <div className="flex items-start gap-3 rounded-2xl border border-amber-200 bg-amber-50 p-4 dark:border-amber-900/50 dark:bg-amber-950/30">
        <AlertTriangle className="mt-0.5 size-5 shrink-0 text-amber-600" aria-hidden />
        <div className="space-y-1 text-sm text-amber-900 dark:text-amber-100">
          <p className="font-medium">{t("settings.categorySetup.waitingTitle")}</p>
          <p>{t("settings.categorySetup.memberNotice")}</p>
        </div>
      </div>
    );
  }

  const busy = apply.isPending || decide.isPending;
  const { suggestion, hasAnySuggestion, selectionCount, bannerError } = selection;

  return (
    <div className="space-y-4">
      <p className="text-muted-foreground text-sm leading-relaxed">
        {t("settings.categorySetup.intro")}
      </p>

      {suggesting && (
        <div className="text-muted-foreground flex items-center gap-2 py-4 text-sm">
          <Loader2 className="size-4 animate-spin" aria-hidden />
          {t("settings.categorySetup.suggesting")}
        </div>
      )}

      {suggestError && (
        <div className="flex items-start gap-3 rounded-2xl border border-amber-200 bg-amber-50 p-4 dark:border-amber-900/50 dark:bg-amber-950/30">
          <AlertTriangle className="mt-0.5 size-5 shrink-0 text-amber-600" aria-hidden />
          <div className="space-y-1 text-sm text-amber-900 dark:text-amber-100">
            <p>{suggestError}</p>
            <p>{t("settings.categorySetup.suggestFailedHint")}</p>
          </div>
        </div>
      )}

      {(bannerError || decideError) && (
        <div className="border-destructive/30 bg-destructive/5 text-destructive rounded-lg border p-3 text-sm">
          {bannerError ?? decideError}
        </div>
      )}

      {suggestion && !hasAnySuggestion && (
        <p className="text-muted-foreground text-sm">{t("settings.categorySetup.noChange")}</p>
      )}

      {suggestion && hasAnySuggestion && (
        <CategorySuggestionList selection={selection} showSample />
      )}

      <div className="flex flex-wrap items-center gap-2 pt-1">
        {suggestion && hasAnySuggestion && (
          <Button
            onClick={onApplyAndStart}
            disabled={busy || (!applied && selectionCount === 0)}
            className="gap-2"
          >
            {busy && <Loader2 className="size-4 animate-spin" aria-hidden />}
            {applied
              ? t("settings.categorySetup.startAnalysis")
              : t("settings.categorySetup.applyAndStart", { n: selectionCount })}
          </Button>
        )}
        {!applied && (
          <Button
            variant={suggestion && hasAnySuggestion ? "outline" : "default"}
            onClick={() => finish("skipped")}
            disabled={busy || suggesting}
          >
            {t("settings.categorySetup.continueDefault")}
          </Button>
        )}
        {!applied && !suggesting && (
          <Button variant="ghost" onClick={runSuggest} disabled={busy} className="gap-2">
            <RefreshCw className="size-4" aria-hidden />
            {suggestion
              ? t("settings.categorySetup.suggestAgain")
              : t("settings.categorySetup.retry")}
          </Button>
        )}
      </div>
      <p className="text-muted-foreground text-xs">{t("settings.categorySetup.editLater")}</p>
    </div>
  );
}

export function CategorySetupGateDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { t } = useTranslation();
  return (
    <Dialog open={open} onOpenChange={(v) => (v ? null : onClose())}>
      <DialogContent className="max-h-[85vh] overflow-y-auto sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <Layers className="text-primary size-5" aria-hidden />
            {t("settings.categorySetup.title")}
          </DialogTitle>
          <DialogDescription>{t("settings.categorySetup.desc")}</DialogDescription>
        </DialogHeader>
        {open && <CategorySetupGate onDecided={onClose} />}
      </DialogContent>
    </Dialog>
  );
}

/** Kimse yükleme ekranında değilken (bağlantı, Trendyol, X) gelen ilk
 *  veri de onay bekler; şerit bunu her sayfada görünür kılar. */
export function CategorySetupBanner() {
  const { t } = useTranslation();
  const pathname = usePathname();
  const setup = useCategorySetup();
  const [open, setOpen] = useState(false);

  const data = setup.data;
  if (!data || data.status !== "pending" || data.pending_batches.length === 0) return null;
  // Yükleme sihirbazı aynı kapıyı sayfa içinde gösterir.
  if (pathname === "/analyze/upload") return null;

  const rows = data.pending_batches.reduce((sum, b) => sum + b.total_rows, 0);

  return (
    <>
      <div
        role="status"
        className="mx-4 mt-4 flex flex-col gap-3 rounded-2xl border border-amber-200 bg-amber-50 p-4 sm:flex-row sm:items-center sm:justify-between md:mx-8 dark:border-amber-900/50 dark:bg-amber-950/30"
      >
        <div className="flex items-start gap-3">
          <Layers className="mt-0.5 size-5 shrink-0 text-amber-600" aria-hidden />
          <div className="space-y-0.5 text-sm text-amber-900 dark:text-amber-100">
            <p className="font-medium">{t("settings.categorySetup.waitingTitle")}</p>
            <p>
              {data.can_decide
                ? t("settings.categorySetup.bannerAdmin", {
                    n: rows.toLocaleString("tr-TR"),
                  })
                : t("settings.categorySetup.memberNotice")}
            </p>
          </div>
        </div>
        {data.can_decide && (
          <Button onClick={() => setOpen(true)} className="shrink-0">
            {t("settings.categorySetup.review")}
          </Button>
        )}
      </div>
      <CategorySetupGateDialog open={open} onClose={() => setOpen(false)} />
    </>
  );
}
