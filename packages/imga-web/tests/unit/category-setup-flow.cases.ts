import type { Route } from "@playwright/test";

import type {
  ApplyCategoriesRequest,
  CategorySetupResponse,
  SuggestCategoriesResponse,
} from "@/hooks/use-onboarding";
import type { BatchJob, MeResponse, UserTenantRole } from "@/lib/types";

import { test as base, expect } from "./digital-audits-browser";

// İlk analiz kapısının gerçek tarayıcıdaki akışı: bekleyen iş ->
// öneri paneli -> karar -> ilerleme. API uçları sahtelenir.
//
// Aynı dizinde iki Next geliştirme sunucusu birlikte çalışamaz; bu
// senaryolar denetim testlerinin sunucusunu paylaşır ve aynı işçide
// koşması için digital-audits-page.spec.tsx tarafından içe aktarılır.

const JOB_ID = "job-1";

const queuedJob: BatchJob = {
  job_id: JOB_ID,
  status: "queued",
  file_name: "ilk-veri.csv",
  file_size_bytes: 1024,
  text_column: "yorum",
  source_column: null,
  auto_create_tickets: false,
  total_rows: 854,
  processed_rows: 0,
  succeeded_rows: 0,
  failed_rows: 0,
  tickets_created: 0,
  duplicates_skipped: 0,
  error_summary: [],
  estimated_seconds: 120,
  triggered_by_user_id: "user-1",
  started_at: null,
  completed_at: null,
  cancelled_at: null,
  created_at: "2026-12-13T10:00:00Z",
  awaiting_category_setup: true,
};

const suggestion: SuggestCategoriesResponse = {
  top_categories: [
    {
      code: "burs_sureci",
      label_tr: "Burs Süreci",
      description: "Burs başvurusu ve sonucu.",
      approx_share_pct: 34,
    },
  ],
  subcategories: [],
  disable_global_codes: ["kargo"],
  rationale: "Kurum e-ticaret yapmıyor.",
  global_usage: [{ code: "teknik_destek", approx_share_pct: 17 }],
  sample_source: "pending_batches",
  sample_count: 100,
};

interface Scenario {
  role?: UserTenantRole;
  suggestStatus?: number;
}

interface Calls {
  suggest: number;
  apply: ApplyCategoriesRequest[];
  decide: string[];
}

const test = base.extend<{
  openApp: (path: string, scenario?: Scenario) => Promise<Calls>;
}>({
  openApp: async ({ context, page, auditOrigin }, provide) => {
    await provide(async (path, { role = "tenant_admin", suggestStatus = 200 } = {}) => {
      const calls: Calls = { suggest: 0, apply: [], decide: [] };
      let decided: "applied" | "skipped" | null = null;
      const me: MeResponse = {
        user: {
          id: "user-1",
          full_name: "Deneme",
          email: "deneme@ornek.com",
          is_super_admin: false,
        },
        active_context: {
          tenant_id: "kurum-1",
          tenant_name: "Örnek Kurum",
          tenant_slug: "ornek",
          role,
          language: "tr",
        },
        available_tenants: [],
      };
      const job = (): BatchJob =>
        decided
          ? {
              ...queuedJob,
              status: "processing",
              processed_rows: 200,
              awaiting_category_setup: false,
            }
          : queuedJob;
      const setup = (): CategorySetupResponse => ({
        status: decided ?? "pending",
        can_decide: role === "tenant_admin",
        pending_batches: decided
          ? []
          : [
              {
                job_id: JOB_ID,
                file_name: queuedJob.file_name,
                total_rows: queuedJob.total_rows,
                created_at: queuedJob.created_at,
              },
            ],
      });
      await context.route("**/mock-api/**", async (route: Route) => {
        const request = route.request();
        const url = new URL(request.url());
        const path = url.pathname.replace("/mock-api", "");
        const method = request.method();
        if (path === "/auth/me") return route.fulfill({ json: me });
        if (path === "/tenants/me/onboarding/category-setup")
          return route.fulfill({ json: setup() });
        if (path === "/tenants/me/onboarding/suggest-categories") {
          calls.suggest += 1;
          if (suggestStatus !== 200)
            return route.fulfill({
              status: suggestStatus,
              json: { detail: { code: "no_llm_credentials", message: "Anahtar yok." } },
            });
          return route.fulfill({ json: suggestion });
        }
        if (path === "/tenants/me/onboarding/apply-categories") {
          calls.apply.push(request.postDataJSON() as ApplyCategoriesRequest);
          return route.fulfill({
            status: 201,
            json: {
              created_categories: ["burs_sureci"],
              created_taxonomies: [],
              disabled_global_codes: ["kargo"],
            },
          });
        }
        if (path === "/tenants/me/onboarding/category-setup/decide") {
          const outcome = (request.postDataJSON() as { outcome: "applied" | "skipped" }).outcome;
          calls.decide.push(outcome);
          decided = outcome;
          return route.fulfill({ json: { status: outcome, released_batches: [JOB_ID] } });
        }
        if (path === "/tenants/me/analyze/batch" && method === "GET")
          return route.fulfill({ json: { jobs: [job()], total: 1 } });
        if (path === `/tenants/me/analyze/batch/${JOB_ID}` && method === "GET")
          return route.fulfill({ json: job() });
        if (path === "/tenants/me/categories")
          return route.fulfill({
            json: {
              categories: [
                { id: "g1", code: "kargo", label_tr: "Kargo / Lojistik", is_global: true },
                { id: "g2", code: "teknik_destek", label_tr: "Teknik Destek", is_global: true },
              ],
            },
          });
        return route.fulfill({ status: 404, json: { detail: "not found" } });
      });
      await page.goto(`${auditOrigin}${path}`);
      return calls;
    });
  },
});

test.describe("ilk analiz kategori kapısı", () => {
  // Sayfalar ilk istekte derlenir; senaryoların bekleme süresini yemesin.
  test.beforeAll(async ({ auditOrigin }, testInfo) => {
    testInfo.setTimeout(180_000);
    for (const path of ["/analyze/upload", "/analyze/upload/history"]) {
      const response = await fetch(`${auditOrigin}${path}`);
      if (!response.ok) throw new Error(`${path} derlenemedi (${response.status}).`);
    }
  });

  test("yönetici öneriyi görür, uygular ve analiz ilerlemesine geçer", async ({
    page,
    openApp,
  }) => {
    const calls = await openApp("/analyze/upload");

    await expect(page.getByText("Adım 3 — Kategoriler")).toBeVisible();
    await expect(page.getByText("Burs Süreci")).toBeVisible();
    await expect(page.getByText("yaklaşık %34")).toBeVisible();
    await expect(
      page.getByText("analiz bekleyen verinizden alınan 100 örnek mesaja"),
    ).toBeVisible();
    await expect(page.getByText("Teknik Destek (yaklaşık %17)")).toBeVisible();
    // Sihirbaz kapıyı sayfa içinde gösterir; üst şerit tekrar etmez.
    await expect(page.getByText("İlk analiz kategori onayı bekliyor")).toHaveCount(0);
    expect(calls.suggest).toBe(1);

    await page.getByRole("button", { name: "Seçilenleri uygula ve analizi başlat (2)" }).click();

    await expect(page.getByText("Adım 3 — İlerleme")).toBeVisible();
    await expect(page.getByText("Adım 3 — Kategoriler")).toHaveCount(0);
    expect(calls.apply).toEqual([
      {
        top_categories: [
          {
            code: "burs_sureci",
            label_tr: "Burs Süreci",
            description: "Burs başvurusu ve sonucu.",
          },
        ],
        subcategories: [],
        disable_global_codes: ["kargo"],
      },
    ]);
    expect(calls.decide).toEqual(["applied"]);
  });

  test("öneri üretilemezse varsayılan kategorilerle devam edilebilir", async ({
    page,
    openApp,
  }) => {
    const calls = await openApp("/analyze/upload", { suggestStatus: 412 });

    await expect(page.getByText("Adım 3 — Kategoriler")).toBeVisible();
    await expect(
      page.getByText("Yeniden deneyebilir ya da varsayılan kategorilerle devam edebilirsiniz."),
    ).toBeVisible();
    await expect(page.getByRole("button", { name: "Tekrar dene" })).toBeVisible();

    await page.getByRole("button", { name: "Varsayılan kategorilerle devam et" }).click();

    await expect(page.getByText("Adım 3 — İlerleme")).toBeVisible();
    expect(calls.apply).toEqual([]);
    expect(calls.decide).toEqual(["skipped"]);
  });

  test("yönetici olmayan üye karar veremez, yalnız bilgilendirilir", async ({ page, openApp }) => {
    const calls = await openApp("/analyze/upload", { role: "analyst" });

    await expect(page.getByText("Adım 3 — Kategoriler")).toBeVisible();
    await expect(
      page.getByText("bir kurum yöneticisinin kategori yapısını onaylaması gerekiyor"),
    ).toBeVisible();
    await expect(
      page.getByRole("button", { name: "Varsayılan kategorilerle devam et" }),
    ).toHaveCount(0);
    expect(calls.suggest).toBe(0);
  });

  test("başka sayfada şerit görünür, düğme kapıyı açar ve karardan sonra şerit kalkar", async ({
    page,
    openApp,
  }) => {
    const calls = await openApp("/analyze/upload/history");

    await expect(page.getByText("İlk analiz kategori onayı bekliyor")).toBeVisible();
    await expect(page.getByText("854 kayıt analiz edilmeyi bekliyor")).toBeVisible();

    await page.getByRole("button", { name: "Önerileri gör" }).click();
    const dialog = page.getByRole("dialog");
    await expect(dialog.getByText("Burs Süreci")).toBeVisible();

    await dialog.getByRole("button", { name: "Varsayılan kategorilerle devam et" }).click();

    await expect(page.getByText("İlk analiz kategori onayı bekliyor")).toHaveCount(0);
    expect(calls.decide).toEqual(["skipped"]);
  });
});
