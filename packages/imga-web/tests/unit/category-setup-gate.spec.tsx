import { expect, test } from "@playwright/test";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createRequire } from "node:module";
import {
  AppRouterContext,
  type AppRouterInstance,
} from "next/dist/shared/lib/app-router-context.shared-runtime";
import { PathnameContext } from "next/dist/shared/lib/hooks-client-context.shared-runtime";
import type { ReactElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { Fragment, jsx, jsxs } from "react/jsx-runtime";

import {
  CategorySetupBanner,
  CategorySetupGate,
} from "@/components/onboarding/category-setup-gate";
import {
  CategorySuggestionList,
  type CategorySuggestionSelection,
} from "@/components/onboarding/category-suggestion-selection";
import {
  CATEGORY_SETUP_QUERY_KEY,
  type CategorySetupResponse,
  type SuggestCategoriesResponse,
} from "@/hooks/use-onboarding";

// Playwright's TSX transform emits its browser-component descriptors. This suite
// renders in Node, so use real React elements in this worker.
const renderRuntime: { Fragment: unknown; jsx: unknown; jsxs: unknown } = createRequire(
  require.resolve("@playwright/test"),
)("playwright/jsx-runtime");
const originalRuntime = { ...renderRuntime };
test.beforeAll(() => {
  Object.assign(renderRuntime, { Fragment, jsx, jsxs });
});
test.afterAll(() => {
  Object.assign(renderRuntime, originalRuntime);
});

const router: AppRouterInstance = {
  back() {},
  forward() {},
  push() {},
  replace() {},
  refresh() {},
  prefetch() {},
};

const waiting: CategorySetupResponse = {
  status: "pending",
  can_decide: true,
  pending_batches: [
    { job_id: "job-1", file_name: "ilk.csv", total_rows: 854, created_at: "2026-12-13T10:00:00Z" },
    { job_id: "job-2", file_name: "ek.csv", total_rows: 146, created_at: "2026-12-13T11:00:00Z" },
  ],
};

function render(node: ReactElement, setup: CategorySetupResponse | null, path = "/") {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, retryOnMount: false } },
  });
  if (setup) client.setQueryData(CATEGORY_SETUP_QUERY_KEY, setup);
  client.setQueryData(
    ["tenant", "categories"],
    [
      { id: "g1", code: "kargo", label_tr: "Kargo / Lojistik", is_global: true },
      { id: "g2", code: "teknik_destek", label_tr: "Teknik Destek", is_global: true },
    ],
  );
  try {
    return renderToStaticMarkup(
      <AppRouterContext.Provider value={router}>
        <PathnameContext.Provider value={path}>
          <QueryClientProvider client={client}>{node}</QueryClientProvider>
        </PathnameContext.Provider>
      </AppRouterContext.Provider>,
    );
  } finally {
    client.clear();
  }
}

test("kurum yöneticisi şeritte bekleyen kayıt sayısını ve önerilere giden düğmeyi görür", () => {
  const html = render(<CategorySetupBanner />, waiting);
  expect(html).toContain("İlk analiz kategori onayı bekliyor");
  expect(html).toContain("1.000 kayıt");
  expect(html).toContain("Önerileri gör");
});

test("yönetici olmayan üye şeritte yalnız bilgilendirme görür", () => {
  const html = render(<CategorySetupBanner />, { ...waiting, can_decide: false });
  expect(html).toContain("kurum yöneticisinin kategori yapısını onaylaması gerekiyor");
  expect(html).not.toContain("Önerileri gör");
});

test("karar verilmiş, bekleyen işi olmayan ya da yükleme sihirbazındaki kurumda şerit çıkmaz", () => {
  expect(render(<CategorySetupBanner />, { ...waiting, status: "skipped" })).toBe("");
  expect(render(<CategorySetupBanner />, { ...waiting, status: "not_required" })).toBe("");
  expect(render(<CategorySetupBanner />, { ...waiting, pending_batches: [] })).toBe("");
  expect(render(<CategorySetupBanner />, waiting, "/analyze/upload")).toBe("");
  expect(render(<CategorySetupBanner />, null)).toBe("");
});

test("kapı yöneticiye varsayılanla devam yolunu her zaman sunar", () => {
  const html = render(<CategorySetupGate />, waiting);
  expect(html).toContain("Varsayılan kategorilerle devam et");
  expect(html).toContain("Ayarlar &gt; Taksonomiler");
});

test("kapı yönetici olmayan üyeye karar düğmesi göstermez", () => {
  const html = render(<CategorySetupGate />, { ...waiting, can_decide: false });
  expect(html).toContain("kurum yöneticisinin kategori yapısını onaylaması gerekiyor");
  expect(html).not.toMatch(/<button/);
});

const suggestion: SuggestCategoriesResponse = {
  top_categories: [
    {
      code: "burs_sureci",
      label_tr: "Burs Süreci",
      description: "Burs başvurusu ve sonucu.",
      approx_share_pct: 34,
    },
    { code: "randevu", label_tr: "Randevu", description: "Randevu planlama." },
  ],
  subcategories: [
    { code: "burs_odeme", label_tr: "Burs Ödemesi", primary_category_code: "burs_sureci" },
  ],
  disable_global_codes: ["kargo"],
  rationale: "Kurum e-ticaret yapmıyor.",
  global_usage: [
    { code: "teknik_destek", approx_share_pct: 17 },
    { code: "kargo", approx_share_pct: 0 },
  ],
  sample_source: "pending_batches",
  sample_count: 100,
};

function selectionFor(data: SuggestCategoriesResponse): CategorySuggestionSelection {
  return {
    suggestion: data,
    selectedTop: new Set(data.top_categories.map((c) => c.code)),
    selectedSub: new Set(data.subcategories.map((s) => s.code)),
    selectedDisable: new Set(data.disable_global_codes),
    rowError: { code: "burs_odeme", message: "Üst kategori de seçilmeli." },
    bannerError: null,
    selectionCount: 4,
    hasAnySuggestion: true,
    load() {},
    reset() {},
    clearErrors() {},
    toggleTop() {},
    toggleSub() {},
    toggleDisable() {},
    buildApplyBody: () => null,
    handleApplyError() {},
  };
}

test("öneri listesi örneklemi, yaklaşık payları ve kapatılacak genel kategorileri gösterir", () => {
  const html = render(
    <CategorySuggestionList selection={selectionFor(suggestion)} showSample />,
    waiting,
  );
  expect(html).toContain("Kurum e-ticaret yapmıyor.");
  expect(html).toContain("analiz bekleyen verinizden alınan 100 örnek mesaja");
  expect(html).toContain("Burs Süreci");
  expect(html).toContain("yaklaşık %34");
  expect(html).toContain("üst: Burs Süreci");
  expect(html).toContain("Üst kategori de seçilmeli.");
  expect(html).toContain("Kargo / Lojistik");
  // Kapatılması önerilen genel kategori "korunan" satırında yer almaz.
  expect(html).toContain("Teknik Destek (yaklaşık %17)");
  expect(html).not.toContain("Kargo / Lojistik (yaklaşık");
  expect(html.match(/type="checkbox"/g)).toHaveLength(4);
});

test("eski yanıt (pay ve örneklem alanları yok) listeyi bozmaz", () => {
  const legacy: SuggestCategoriesResponse = {
    top_categories: suggestion.top_categories.map(({ code, label_tr, description }) => ({
      code,
      label_tr,
      description,
    })),
    subcategories: [],
    disable_global_codes: [],
    rationale: "",
  };
  const html = render(<CategorySuggestionList selection={selectionFor(legacy)} />, waiting);
  expect(html).toContain("Randevu");
  expect(html).not.toContain("yaklaşık");
  expect(html).not.toContain("örnek mesaja");
});
