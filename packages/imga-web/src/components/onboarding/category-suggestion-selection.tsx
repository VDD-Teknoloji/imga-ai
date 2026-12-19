"use client";

// AI kategori önerisinin seçim durumu ve listesi. İki tüketici aynı
// uygulamayı paylaşır: Ayarlar > Taksonomiler diyaloğu ve ilk analiz
// öncesi kategori kurulum kapısı.

import { useCallback, useMemo, useState } from "react";

import { useCategories } from "@/hooks/use-categories";
import {
  apiErrorMessage,
  extractCodeFromMessage,
  type ApplyCategoriesRequest,
  type SuggestCategoriesResponse,
} from "@/hooks/use-onboarding";
import { ApiError } from "@/lib/api-client";
import { useTranslation } from "@/lib/i18n/use-translation";

interface RowError {
  code: string;
  message: string;
}

export interface CategorySuggestionSelection {
  suggestion: SuggestCategoriesResponse | null;
  selectedTop: ReadonlySet<string>;
  selectedSub: ReadonlySet<string>;
  selectedDisable: ReadonlySet<string>;
  rowError: RowError | null;
  bannerError: string | null;
  selectionCount: number;
  hasAnySuggestion: boolean;
  /** Öneriyi yerleştirir ve tüm maddeleri seçili başlatır. */
  load: (data: SuggestCategoriesResponse) => void;
  reset: () => void;
  clearErrors: () => void;
  toggleTop: (code: string, checked: boolean) => void;
  toggleSub: (code: string, checked: boolean) => void;
  toggleDisable: (code: string, checked: boolean) => void;
  /** Seçimden apply gövdesi üretir; üst kategorisi seçilmemiş bir alt
   *  kategori varsa satır hatası yazar ve null döner. */
  buildApplyBody: () => ApplyCategoriesRequest | null;
  handleApplyError: (err: unknown) => void;
}

function withToggle(prev: ReadonlySet<string>, code: string, checked: boolean): Set<string> {
  const next = new Set(prev);
  if (checked) next.add(code);
  else next.delete(code);
  return next;
}

export function useCategorySuggestionSelection(): CategorySuggestionSelection {
  const { t } = useTranslation();
  const [suggestion, setSuggestion] = useState<SuggestCategoriesResponse | null>(null);
  const [selectedTop, setSelectedTop] = useState<ReadonlySet<string>>(new Set());
  const [selectedSub, setSelectedSub] = useState<ReadonlySet<string>>(new Set());
  const [selectedDisable, setSelectedDisable] = useState<ReadonlySet<string>>(new Set());
  const [rowError, setRowError] = useState<RowError | null>(null);
  const [bannerError, setBannerError] = useState<string | null>(null);

  const load = useCallback((data: SuggestCategoriesResponse) => {
    setSuggestion(data);
    setSelectedTop(new Set(data.top_categories.map((c) => c.code)));
    setSelectedSub(new Set(data.subcategories.map((s) => s.code)));
    setSelectedDisable(new Set(data.disable_global_codes));
    setRowError(null);
    setBannerError(null);
  }, []);

  const reset = useCallback(() => {
    setSuggestion(null);
    setSelectedTop(new Set());
    setSelectedSub(new Set());
    setSelectedDisable(new Set());
    setRowError(null);
    setBannerError(null);
  }, []);

  const clearErrors = useCallback(() => {
    setRowError(null);
    setBannerError(null);
  }, []);

  const toggleTop = useCallback(
    (code: string, checked: boolean) => setSelectedTop((prev) => withToggle(prev, code, checked)),
    [],
  );
  const toggleSub = useCallback(
    (code: string, checked: boolean) => setSelectedSub((prev) => withToggle(prev, code, checked)),
    [],
  );
  const toggleDisable = useCallback(
    (code: string, checked: boolean) =>
      setSelectedDisable((prev) => withToggle(prev, code, checked)),
    [],
  );

  const buildApplyBody = useCallback((): ApplyCategoriesRequest | null => {
    if (!suggestion) return null;
    setRowError(null);
    setBannerError(null);

    // Alt kategori, henüz var olmayan önerilmiş bir üst kategoriye
    // bağlı olabilir. Üst kategori seçilmeden alt kategori gönderilirse
    // apply-categories 400 döner; hatayı düzeltilecek satıra yaz.
    const suggestedTopCodes = new Set(suggestion.top_categories.map((c) => c.code));
    const orphan = suggestion.subcategories.find(
      (s) =>
        selectedSub.has(s.code) &&
        suggestedTopCodes.has(s.primary_category_code) &&
        !selectedTop.has(s.primary_category_code),
    );
    if (orphan) {
      setRowError({
        code: orphan.code,
        message: t("settings.taxonomies.aiSuggest.parentRequired", {
          parent: orphan.primary_category_code,
        }),
      });
      return null;
    }

    return {
      top_categories: suggestion.top_categories
        .filter((c) => selectedTop.has(c.code))
        .map((c) => ({ code: c.code, label_tr: c.label_tr, description: c.description || null })),
      subcategories: suggestion.subcategories
        .filter((s) => selectedSub.has(s.code))
        .map((s) => ({
          code: s.code,
          label_tr: s.label_tr,
          primary_category_code: s.primary_category_code,
        })),
      disable_global_codes: suggestion.disable_global_codes.filter((c) => selectedDisable.has(c)),
    };
  }, [suggestion, selectedTop, selectedSub, selectedDisable, t]);

  const handleApplyError = useCallback(
    (err: unknown) => {
      const message = apiErrorMessage(err, t("settings.taxonomies.aiSuggest.applyFailed"));
      if (err instanceof ApiError && (err.status === 400 || err.status === 409)) {
        const code = extractCodeFromMessage(message);
        if (code) {
          setRowError({ code, message });
          return;
        }
      }
      setBannerError(message);
    },
    [t],
  );

  const selectionCount = selectedTop.size + selectedSub.size + selectedDisable.size;
  const hasAnySuggestion =
    suggestion !== null &&
    (suggestion.top_categories.length > 0 ||
      suggestion.subcategories.length > 0 ||
      suggestion.disable_global_codes.length > 0);

  return {
    suggestion,
    selectedTop,
    selectedSub,
    selectedDisable,
    rowError,
    bannerError,
    selectionCount,
    hasAnySuggestion,
    load,
    reset,
    clearErrors,
    toggleTop,
    toggleSub,
    toggleDisable,
    buildApplyBody,
    handleApplyError,
  };
}

function sharePercent(value: number | null | undefined): number | null {
  return typeof value === "number" && Number.isFinite(value) ? Math.round(value) : null;
}

export function CategorySuggestionList({
  selection,
  showSample = false,
  selectedParents,
}: {
  selectedParents?: ReadonlySet<string>;
  selection: CategorySuggestionSelection;
  /** Örneklemin kaynağını ve boyutunu göster (ilk analiz kapısı). */
  showSample?: boolean;
}) {
  const { t } = useTranslation();
  const categories = useCategories();
  const globalLabelByCode = useMemo(
    () =>
      new Map((categories.data ?? []).filter((c) => c.is_global).map((c) => [c.code, c.label_tr])),
    [categories.data],
  );

  const { suggestion, rowError } = selection;
  if (!suggestion) return null;

  const usage = (suggestion.global_usage ?? []).filter((u) =>
    selectedParents
      ? selectedParents.has(u.code)
      : !suggestion.disable_global_codes.includes(u.code),
  );
  const sampleSource = suggestion.sample_source ?? "none";
  const sampleCount = suggestion.sample_count ?? 0;

  return (
    <div className="space-y-5">
      {suggestion.rationale && (
        <p className="bg-muted/40 rounded-lg p-3 text-sm leading-relaxed">{suggestion.rationale}</p>
      )}

      {showSample && (
        <p className="text-muted-foreground text-xs">
          {sampleSource === "pending_batches"
            ? t("settings.categorySetup.sample.pending", { n: sampleCount })
            : sampleSource === "reviews"
              ? t("settings.categorySetup.sample.reviews", { n: sampleCount })
              : t("settings.categorySetup.sample.none")}
        </p>
      )}

      {suggestion.top_categories.length > 0 && (
        <section className="space-y-2">
          <h4 className="text-sm font-medium">
            {t("settings.taxonomies.aiSuggest.topCategoriesTitle")}
          </h4>
          <ul className="space-y-1.5">
            {suggestion.top_categories.map((c) => {
              const share = sharePercent(c.approx_share_pct);
              return (
                <li key={c.code} className="rounded-md border p-2">
                  <label className="flex items-start gap-2 text-sm">
                    <input
                      type="checkbox"
                      checked={selection.selectedTop.has(c.code)}
                      onChange={(e) => selection.toggleTop(c.code, e.target.checked)}
                      className="accent-primary mt-0.5 size-4 shrink-0"
                    />
                    <span className="flex-1">
                      <span className="font-medium">{c.label_tr}</span>{" "}
                      <code className="text-muted-foreground text-xs">{c.code}</code>
                      {share !== null && (
                        <span className="text-muted-foreground ml-2 text-xs tabular-nums">
                          {t("settings.categorySetup.share", { n: share })}
                        </span>
                      )}
                      {c.description && (
                        <p className="text-muted-foreground mt-0.5 text-xs">{c.description}</p>
                      )}
                      {rowError?.code === c.code && (
                        <p className="text-destructive mt-1 text-xs">{rowError.message}</p>
                      )}
                    </span>
                  </label>
                </li>
              );
            })}
          </ul>
        </section>
      )}

      {suggestion.subcategories.length > 0 && (
        <section className="space-y-2">
          <h4 className="text-sm font-medium">
            {t("settings.taxonomies.aiSuggest.subcategoriesTitle")}
          </h4>
          <ul className="space-y-1.5">
            {suggestion.subcategories.map((s) => (
              <li key={s.code} className="rounded-md border p-2">
                <label className="flex items-start gap-2 text-sm">
                  <input
                    type="checkbox"
                    disabled={selectedParents && !selectedParents.has(s.primary_category_code)}
                    checked={
                      selection.selectedSub.has(s.code) &&
                      (!selectedParents || selectedParents.has(s.primary_category_code))
                    }
                    onChange={(e) => selection.toggleSub(s.code, e.target.checked)}
                    className="accent-primary mt-0.5 size-4 shrink-0"
                  />
                  <span className="flex-1">
                    <span className="font-medium">{s.label_tr}</span>{" "}
                    <code className="text-muted-foreground text-xs">{s.code}</code>
                    <p className="text-muted-foreground mt-0.5 text-xs">
                      {t("settings.taxonomies.aiSuggest.subOf", {
                        parent:
                          globalLabelByCode.get(s.primary_category_code) ??
                          suggestion.top_categories.find((c) => c.code === s.primary_category_code)
                            ?.label_tr ??
                          s.primary_category_code,
                      })}
                    </p>
                    {rowError?.code === s.code && (
                      <p className="text-destructive mt-1 text-xs">{rowError.message}</p>
                    )}
                  </span>
                </label>
              </li>
            ))}
          </ul>
        </section>
      )}

      {!selectedParents && suggestion.disable_global_codes.length > 0 && (
        <section className="space-y-2">
          <h4 className="text-sm font-medium">{t("settings.taxonomies.aiSuggest.disableTitle")}</h4>
          <ul className="space-y-1.5">
            {suggestion.disable_global_codes.map((code) => (
              <li key={code} className="rounded-md border p-2">
                <label className="flex items-start gap-2 text-sm">
                  <input
                    type="checkbox"
                    checked={selection.selectedDisable.has(code)}
                    onChange={(e) => selection.toggleDisable(code, e.target.checked)}
                    className="accent-primary mt-0.5 size-4 shrink-0"
                  />
                  <span className="flex-1">
                    <span className="font-medium">{globalLabelByCode.get(code) ?? code}</span>{" "}
                    <code className="text-muted-foreground text-xs">{code}</code>
                    {rowError?.code === code && (
                      <p className="text-destructive mt-1 text-xs">{rowError.message}</p>
                    )}
                  </span>
                </label>
              </li>
            ))}
          </ul>
        </section>
      )}

      {usage.length > 0 && (
        <section className="space-y-1">
          <h4 className="text-sm font-medium">{t("settings.categorySetup.keptTitle")}</h4>
          <p className="text-muted-foreground text-xs leading-relaxed">
            {usage
              .map(
                (u) =>
                  `${globalLabelByCode.get(u.code) ?? u.code} (${t("settings.categorySetup.share", {
                    n: Math.round(u.approx_share_pct),
                  })})`,
              )
              .join(" · ")}
          </p>
        </section>
      )}
    </div>
  );
}
