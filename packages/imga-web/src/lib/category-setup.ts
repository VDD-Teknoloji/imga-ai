import type {
  CategorySetupResponse,
  SetupSelection,
  SuggestCategoriesResponse,
} from "@/hooks/use-onboarding";
import { autoSlug } from "@/lib/slug";

export type Additions = Pick<SetupSelection, "top_categories" | "subcategories">;

export interface SetupDraft extends Additions {
  enabled: ReadonlyMap<string, boolean>;
  active: ReadonlyMap<string, boolean>;
}

interface Suggestions {
  suggestion: SuggestCategoriesResponse | null;
  selectedTop: ReadonlySet<string>;
  selectedSub: ReadonlySet<string>;
  selectedDisable: ReadonlySet<string>;
}

export function categoryCode(label: string, reserved: Set<string>) {
  const slug = autoSlug(label).replaceAll("-", "_");
  const base = (/^[a-z]/.test(slug) ? slug : `k_${slug}`).slice(0, 64);
  let code = base;
  for (let n = 2; reserved.has(code) || code === "belirsiz" || code === "diger"; n++) {
    const suffix = `_${n}`;
    code = base.slice(0, 64 - suffix.length) + suffix;
  }
  return code;
}

export function buildSetupSelection(
  setup: CategorySetupResponse,
  draft: SetupDraft,
  suggestions: Suggestions,
) {
  const { suggestion, selectedTop, selectedSub, selectedDisable } = suggestions;
  const categories = setup.categories ?? [];
  const subcategories = setup.subcategories ?? [];
  const enabled = categories.filter(
    (c) =>
      c.code === "diger" ||
      (draft.enabled.get(c.code) ?? (c.is_enabled && !selectedDisable.has(c.code))),
  );
  const tops = [
    ...(suggestion?.top_categories ?? [])
      .filter((c) => selectedTop.has(c.code))
      .map(({ code, label_tr, description }) => ({
        code,
        label_tr,
        description: description || null,
      })),
    ...draft.top_categories,
  ];
  const parents = [...enabled, ...tops];
  const parentCodes = new Set(parents.map((c) => c.code));
  const active = subcategories.filter(
    (sub) =>
      sub.primary_category_code &&
      parentCodes.has(sub.primary_category_code) &&
      (draft.active.get(sub.code) ?? sub.is_active),
  );
  const subs = [
    ...(suggestion?.subcategories ?? []).filter((sub) => selectedSub.has(sub.code)),
    ...draft.subcategories,
  ].filter((sub) => parentCodes.has(sub.primary_category_code));
  const selection: SetupSelection = {
    enabled_category_codes: enabled.map((c) => c.code),
    active_subcategory_codes: active.map((s) => s.code),
    top_categories: tops,
    subcategories: subs,
  };
  return {
    selection,
    parents,
    parentCodes,
    mainCount: parents.length,
    subCount: active.length + subs.length,
    valid: parents.some((c) => c.code !== "diger" && c.code !== "belirsiz"),
  };
}
