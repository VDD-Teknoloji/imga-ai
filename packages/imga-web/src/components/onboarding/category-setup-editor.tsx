"use client";

import { useState } from "react";
import { Plus } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type { CategorySetupResponse, SuggestCategoriesResponse } from "@/hooks/use-onboarding";
import { categoryCode, type SetupDraft, type buildSetupSelection } from "@/lib/category-setup";
import { useTranslation } from "@/lib/i18n/use-translation";

interface EditorProps {
  setup: CategorySetupResponse;
  draft: SetupDraft;
  onChange: (next: SetupDraft) => void;
  suggestion: SuggestCategoriesResponse | null;
  selected: ReturnType<typeof buildSetupSelection>;
}

export function DefaultCategories({ setup, draft, onChange, suggestion, selected }: EditorProps) {
  const { t, locale } = useTranslation();
  return (
    <section className="space-y-2">
      <h3 className="text-base font-semibold">{t("settings.categorySetup.defaults")}</h3>
      <ul className="grid gap-2 sm:grid-cols-2">
        {setup.categories?.map((item) => {
          const enabled = selected.parentCodes.has(item.code);
          const children = setup.subcategories?.filter(
            (s) => s.primary_category_code === item.code,
          );
          const fixed = item.code === "diger";
          return (
            <li key={item.code} className="rounded-xl border p-3 text-sm">
              <label className="flex flex-wrap items-center gap-2 font-medium">
                <input
                  type="checkbox"
                  className="accent-primary size-4"
                  checked={enabled}
                  disabled={fixed}
                  onChange={(e) =>
                    onChange({
                      ...draft,
                      enabled: new Map(draft.enabled).set(item.code, e.target.checked),
                    })
                  }
                />
                {locale === "en" ? item.label_en || item.label_tr : item.label_tr}
                {fixed ? (
                  <span className="bg-muted text-muted-foreground rounded-full px-2 py-0.5 text-xs">
                    {t("settings.categorySetup.alwaysOn")}
                  </span>
                ) : suggestion?.disable_global_codes.includes(item.code) ? (
                  <span className="text-muted-foreground text-xs">
                    {t("settings.categorySetup.offSuggestion")}
                  </span>
                ) : null}
              </label>
              {children?.length ? (
                <ul className="mt-2 ml-2 space-y-1.5 border-l pl-3">
                  {children.map((child) => (
                    <li key={child.code}>
                      <label className="flex items-start gap-2 text-sm has-disabled:opacity-50">
                        <input
                          type="checkbox"
                          className="accent-primary mt-0.5 size-4 shrink-0"
                          checked={selected.selection.active_subcategory_codes.includes(child.code)}
                          disabled={!enabled}
                          onChange={(e) =>
                            onChange({
                              ...draft,
                              active: new Map(draft.active).set(child.code, e.target.checked),
                            })
                          }
                        />
                        {child.label_tr}
                      </label>
                    </li>
                  ))}
                </ul>
              ) : null}
            </li>
          );
        })}
      </ul>
    </section>
  );
}

export function AddCategories({ setup, draft, onChange, suggestion, selected }: EditorProps) {
  const { t, locale } = useTranslation();
  const [mainName, setMainName] = useState("");
  const [description, setDescription] = useState("");
  const [subName, setSubName] = useState("");
  const [parent, setParent] = useState("");
  const chosen = selected.parentCodes.has(parent) ? parent : (selected.parents[0]?.code ?? "");
  const mains = [
    ...(setup.categories ?? []),
    ...(suggestion?.top_categories ?? []),
    ...draft.top_categories,
  ];
  const subs = [
    ...(setup.subcategories ?? []),
    ...(suggestion?.subcategories ?? []),
    ...draft.subcategories,
  ];
  const sameName = (a: string, b: string) =>
    a.trim().toLocaleLowerCase("tr") === b.trim().toLocaleLowerCase("tr");
  const duplicateMain = mains.some((m) => sameName(mainName, m.label_tr));
  const duplicateSub = subs.some(
    (s) => s.primary_category_code === chosen && sameName(subName, s.label_tr),
  );

  function addMain() {
    const code = categoryCode(mainName, new Set(mains.map((m) => m.code)));
    onChange({
      ...draft,
      top_categories: [
        ...draft.top_categories,
        { code, label_tr: mainName.trim(), description: description.trim() || null },
      ],
    });
    setMainName("");
    setDescription("");
    setParent(code);
  }

  function addSub() {
    const code = categoryCode(subName, new Set(subs.map((s) => s.code)));
    onChange({
      ...draft,
      subcategories: [
        ...draft.subcategories,
        { code, label_tr: subName.trim(), primary_category_code: chosen },
      ],
    });
    setSubName("");
  }

  return (
    <section className="space-y-3">
      <h3 className="text-base font-semibold">{t("settings.categorySetup.new")}</h3>
      <div className="grid gap-3 sm:grid-cols-2">
        <div className="min-w-0 space-y-3 rounded-xl border p-3">
          <label className="block space-y-1 text-sm">
            <span>{t("settings.categorySetup.mainName")}</span>
            <Input maxLength={255} value={mainName} onChange={(e) => setMainName(e.target.value)} />
          </label>
          <label className="block space-y-1 text-sm">
            <span>{t("settings.categorySetup.description")}</span>
            <Input value={description} onChange={(e) => setDescription(e.target.value)} />
          </label>
          {duplicateMain && (
            <p className="text-destructive text-xs">{t("settings.categorySetup.duplicate")}</p>
          )}
          <Button
            type="button"
            onClick={addMain}
            disabled={!mainName.trim() || duplicateMain}
            variant="outline"
          >
            <Plus aria-hidden />
            {t("settings.categorySetup.addMain")}
          </Button>
          {draft.top_categories.map((c) => (
            <label key={c.code} className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                className="accent-primary size-4 shrink-0"
                checked
                onChange={() =>
                  onChange({
                    ...draft,
                    top_categories: draft.top_categories.filter((item) => item.code !== c.code),
                    subcategories: draft.subcategories.filter(
                      (item) => item.primary_category_code !== c.code,
                    ),
                  })
                }
              />
              <span>
                {c.label_tr}
                {c.description && (
                  <span className="text-muted-foreground block text-xs">{c.description}</span>
                )}
              </span>
            </label>
          ))}
        </div>
        <div className="min-w-0 space-y-3 rounded-xl border p-3">
          <label className="block space-y-1 text-sm">
            <span>{t("settings.categorySetup.parent")}</span>
            <select
              className="border-input bg-background h-8 w-full rounded-lg border px-2"
              value={chosen}
              onChange={(e) => setParent(e.target.value)}
            >
              {selected.parents.map((c) => (
                <option key={c.code} value={c.code}>
                  {locale === "en" && "label_en" in c ? c.label_en || c.label_tr : c.label_tr}
                </option>
              ))}
            </select>
          </label>
          <label className="block space-y-1 text-sm">
            <span>{t("settings.categorySetup.subName")}</span>
            <Input maxLength={128} value={subName} onChange={(e) => setSubName(e.target.value)} />
          </label>
          {duplicateSub && (
            <p className="text-destructive text-xs">{t("settings.categorySetup.duplicate")}</p>
          )}
          <Button
            type="button"
            onClick={addSub}
            disabled={!chosen || !subName.trim() || duplicateSub}
            variant="outline"
          >
            <Plus aria-hidden />
            {t("settings.categorySetup.addSub")}
          </Button>
          {draft.subcategories.map((sub) => (
            <label
              key={sub.code}
              className="flex items-center gap-2 text-sm has-disabled:opacity-50"
            >
              <input
                type="checkbox"
                className="accent-primary size-4 shrink-0"
                checked={selected.parentCodes.has(sub.primary_category_code)}
                disabled={!selected.parentCodes.has(sub.primary_category_code)}
                onChange={() =>
                  onChange({
                    ...draft,
                    subcategories: draft.subcategories.filter((item) => item.code !== sub.code),
                  })
                }
              />
              <span>
                {sub.label_tr}
                <span className="text-muted-foreground block text-xs">
                  {mains.find((c) => c.code === sub.primary_category_code)?.label_tr}
                </span>
              </span>
            </label>
          ))}
        </div>
      </div>
    </section>
  );
}
