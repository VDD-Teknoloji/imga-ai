"use client";

// WS1 — /settings/taxonomies "Yapay Zekâ ile Öner" akışı.
//
// suggest-categories PERSIST ETMEZ (yalnız döner); kullanıcı üç
// bölümden (yeni ana kategoriler / alt kategoriler / kapatılması
// önerilen globaller) istediği alt kümeyi işaretler, apply-categories
// tek transaction'da yazar. 412 (LLM anahtarı yok) proaktif olarak
// useLlmCredentials ile kapılanır — root-cause-dialog.tsx'teki
// NoCredentialBanner deseniyle aynı; sunucu yine de 412/503 dönerse
// aynı sabit Türkçe mesajlar toast olarak gösterilir (apiRequest
// `detail` alanı string olmayan gövdeleri "HTTP nnn"e düşürdüğü için
// bu iki durumda gövdeyi ayrıştırmaya çalışmak yerine sabit metin
// tercih edilir — bkz. use-onboarding.apiErrorMessage yorumu).
//
// apply-categories tek transaction: ilk çakışma tüm isteği düşürür.
// Satır-düzeyi hata gösterimi bu yüzden bir liste değil TEK bir
// {code, message} — hata mesajındaki (Python !r ile gömülü) kodu
// extractCodeFromMessage ile ayrıştırıp ilgili satırın altına basar;
// kod çıkaramazsa genel bir banner'a düşer.

import { useRouter } from "next/navigation";
import { useEffect } from "react";
import { AlertTriangle, ArrowRight, Loader2, Sparkles } from "lucide-react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  CategorySuggestionList,
  useCategorySuggestionSelection,
} from "@/components/onboarding/category-suggestion-selection";
import { useLlmCredentials } from "@/hooks/use-llm-credentials";
import { apiErrorMessage, useApplyCategories, useSuggestCategories } from "@/hooks/use-onboarding";
import { ApiError } from "@/lib/api-client";
import { useTranslation } from "@/lib/i18n/use-translation";

interface CategorySuggestionDialogProps {
  open: boolean;
  onClose: () => void;
}

export function CategorySuggestionDialog({ open, onClose }: CategorySuggestionDialogProps) {
  const { t } = useTranslation();
  const router = useRouter();

  const credentials = useLlmCredentials();
  const hasActiveKey = (credentials.data ?? []).some((c) => c.is_active);
  const credentialsLoaded = !credentials.isLoading;

  const suggest = useSuggestCategories();
  const apply = useApplyCategories();
  const selection = useCategorySuggestionSelection();
  const { suggestion, bannerError, selectionCount, hasAnySuggestion, reset, load } = selection;

  // Reset on open — same form-mirror pattern as CreateModal/EditModal
  // in this page's parent (/settings/taxonomies).
  useEffect(() => {
    if (open) reset();
  }, [open, reset]);

  function onSuggest() {
    selection.clearErrors();
    suggest.mutate(
      {},
      {
        onSuccess: load,
        onError: (err) => {
          if (err instanceof ApiError && err.status === 412) {
            toast.error(t("settings.taxonomies.aiSuggest.noCredentials"));
            return;
          }
          if (err instanceof ApiError && err.status === 503) {
            toast.error(t("settings.taxonomies.aiSuggest.providerUnavailable"));
            return;
          }
          toast.error(apiErrorMessage(err, t("settings.taxonomies.aiSuggest.suggestFailed")));
        },
      },
    );
  }

  function onApply() {
    const body = selection.buildApplyBody();
    if (!body) return;
    apply.mutate(body, {
      onSuccess: (result) => {
        const total =
          result.created_categories.length +
          result.created_taxonomies.length +
          result.disabled_global_codes.length;
        toast.success(t("settings.taxonomies.aiSuggest.applied", { n: total }));
        onClose();
      },
      onError: selection.handleApplyError,
    });
  }

  const canApply = suggestion !== null && selectionCount > 0 && !apply.isPending;

  return (
    <Dialog open={open} onOpenChange={(v) => (v ? null : onClose())}>
      <DialogContent className="max-h-[85vh] overflow-y-auto sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <Sparkles className="text-primary size-5" aria-hidden />
            {t("settings.taxonomies.aiSuggest.title")}
          </DialogTitle>
          <DialogDescription>{t("settings.taxonomies.aiSuggest.desc")}</DialogDescription>
        </DialogHeader>

        {credentialsLoaded && !hasActiveKey && (
          <div className="flex flex-col gap-3 rounded-2xl border border-amber-200 bg-amber-50 p-4 sm:flex-row sm:items-center sm:justify-between dark:border-amber-900/50 dark:bg-amber-950/30">
            <div className="flex items-start gap-3">
              <AlertTriangle className="mt-0.5 size-5 text-amber-600" aria-hidden />
              <p className="text-sm text-amber-900 dark:text-amber-100">
                {t("settings.taxonomies.aiSuggest.noCredentials")}
              </p>
            </div>
            <Button
              onClick={() => router.push("/settings/integrations")}
              variant="outline"
              className="shrink-0 gap-2"
            >
              {t("settings.taxonomies.aiSuggest.addKey")}
              <ArrowRight className="size-4" aria-hidden />
            </Button>
          </div>
        )}

        {bannerError && (
          <div className="border-destructive/30 bg-destructive/5 rounded-lg border p-3 text-sm text-destructive">
            {bannerError}
          </div>
        )}

        {!suggestion && (
          <div className="flex flex-col items-center gap-3 py-6 text-center">
            <p className="text-muted-foreground text-sm">
              {t("settings.taxonomies.aiSuggest.intro")}
            </p>
            <Button
              onClick={onSuggest}
              disabled={suggest.isPending || !credentialsLoaded || !hasActiveKey}
              className="gap-2"
            >
              {suggest.isPending ? (
                <Loader2 className="size-4 animate-spin" aria-hidden />
              ) : (
                <Sparkles className="size-4" aria-hidden />
              )}
              {suggest.isPending
                ? t("settings.taxonomies.aiSuggest.loading")
                : t("settings.taxonomies.aiSuggest.suggestButton")}
            </Button>
          </div>
        )}

        {suggestion && !hasAnySuggestion && (
          <p className="text-muted-foreground py-4 text-sm">
            {t("settings.taxonomies.aiSuggest.empty")}
          </p>
        )}

        {suggestion && hasAnySuggestion && <CategorySuggestionList selection={selection} />}

        <DialogFooter>
          <Button variant="ghost" onClick={onClose}>
            {t("common.cancel")}
          </Button>
          {suggestion && hasAnySuggestion && (
            <Button onClick={onApply} disabled={!canApply} className="gap-2">
              {apply.isPending && <Loader2 className="size-4 animate-spin" aria-hidden />}
              {t("settings.taxonomies.aiSuggest.apply", { n: selectionCount })}
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
