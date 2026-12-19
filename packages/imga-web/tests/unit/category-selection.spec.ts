import { expect, test } from "@playwright/test";

import type { CategorySetupResponse } from "@/hooks/use-onboarding";
import { buildSetupSelection, categoryCode, type SetupDraft } from "@/lib/category-setup";

const setup: CategorySetupResponse = {
  status: "pending",
  can_decide: true,
  pending_batches: [],
  categories: [
    { code: "kargo", label_tr: "Kargo", label_en: null, is_enabled: true, is_global: true },
    { code: "diger", label_tr: "Diğer", label_en: "Other", is_enabled: true, is_global: true },
  ],
  subcategories: [
    { code: "teslim", label_tr: "Teslim", primary_category_code: "kargo", is_active: true },
    { code: "yorum", label_tr: "Yorum", primary_category_code: "diger", is_active: false },
    { code: "eski", label_tr: "Eski", primary_category_code: null, is_active: true },
  ],
};

const draft: SetupDraft = {
  enabled: new Map(),
  active: new Map(),
  top_categories: [],
  subcategories: [],
};

const suggested = {
  suggestion: {
    top_categories: [{ code: "uye", label_tr: "Üye", description: "" }],
    subcategories: [{ code: "kayit", label_tr: "Kayıt", primary_category_code: "uye" }],
    disable_global_codes: ["kargo", "diger"],
    rationale: "",
  },
  selectedDisable: new Set(["kargo", "diger"]),
  selectedTop: new Set<string>(),
  selectedSub: new Set(["kayit"]),
};

test("diger is fixed and items without selected parents are excluded from counts and payload", () => {
  const selected = buildSetupSelection(
    setup,
    { ...draft, enabled: new Map([["diger", false]]) },
    suggested,
  );
  expect(selected.valid).toBe(false);
  expect(selected.selection).toEqual({
    enabled_category_codes: ["diger"],
    active_subcategory_codes: [],
    top_categories: [],
    subcategories: [],
  });
  expect(selected.mainCount).toBe(1);
  expect(selected.subCount).toBe(0);
});

test("explicit choices override suggestions and retain enabled children", () => {
  const selected = buildSetupSelection(
    setup,
    {
      ...draft,
      enabled: new Map([["kargo", true]]),
      active: new Map([["yorum", true]]),
    },
    { ...suggested, selectedTop: new Set(["uye"]) },
  );
  expect(selected.valid).toBe(true);
  expect(selected.selection.active_subcategory_codes).toEqual(["teslim", "yorum"]);
  expect(selected.selection.subcategories).toEqual(suggested.suggestion.subcategories);
  expect(selected.mainCount).toBe(3);
  expect(selected.subCount).toBe(3);
});

test("inline codes normalize Turkish labels, avoid collisions and fit the settings limit", () => {
  expect(categoryCode("Ürün Değişimi", new Set())).toBe("urun_degisimi");
  expect(categoryCode("Diğer", new Set())).toBe("diger_2");
  expect(categoryCode("1. Ödeme", new Set())).toMatch(/^[a-z][a-z0-9_]*$/);
  expect(categoryCode("a".repeat(100), new Set(["a".repeat(64)]))).toBe("a".repeat(62) + "_2");
});
