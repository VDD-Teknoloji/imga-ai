import { expect, test } from "@playwright/test";

import { expertError, explanationKey } from "@/hooks/use-category-expert";
import { ApiError } from "@/lib/api-client";
import { assistant } from "@/lib/i18n/dictionaries/assistant";

test("a different review, category, subcategory or override clears the displayed explanation", () => {
  const original = {
    id: "review-1",
    text_hash: "hash-1",
    categorization: { primary: "kargo", primary_confidence: 0.8 },
    company_perspective: { code: "teslimat", label_tr: "Teslimat" },
    overrides_applied: [],
  };
  const key = explanationKey(original);
  expect(explanationKey(structuredClone(original))).toBe(key);
  for (const change of [
    { id: "review-2" },
    { text_hash: "hash-2" },
    { categorization: { primary: "odeme", primary_confidence: 0.8 } },
    { company_perspective: { code: null, label_tr: null } },
    { overrides_applied: [{ layer: "user_correction" }] },
    { overrides_applied: [{ layer: "knowledge_base" }] },
  ]) {
    expect(explanationKey({ ...original, ...change })).not.toBe(key);
  }
});

test("expert errors are localized and ordinary assistant errors retain their fallback", () => {
  const codes = ["not_configured", "credit_exhausted", "rate_limited", "timeout", "provider_error"];
  for (const locale of ["tr", "en"] as const) {
    const t = (key: string) => assistant[locale][key] ?? "";
    const messages = codes.map((code) =>
      expertError(new ApiError(502, "", { detail: { code } }), locale, t),
    );
    expect(messages.every(Boolean)).toBe(true);
    expect(new Set(messages).size).toBe(codes.length);
    const refusal = { code: "excluded", message_tr: "Kapsam dışı", message_en: "Excluded" };
    expect(expertError(new ApiError(422, "", { detail: refusal }), locale, t)).toBe(
      locale === "tr" ? refusal.message_tr : refusal.message_en,
    );
    expect(expertError(new ApiError(422, "", { detail: [] }), locale, t)).toBeNull();
    expect(expertError(new Error("request failed"), locale, t)).toBeNull();
  }
});
