import type { Route } from "@playwright/test";

import type {
  DecideCategorySetupRequest,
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
  /** Süper yönetici için yalnız WAITING_TENANT listede veri bekletir. */
  superAdmin?: boolean;
  startWithoutTenant?: boolean;
  queueCleared?: boolean;
}

const HOME_TENANT = "kurum-1";
const WAITING_TENANT = "kurum-2";

interface Calls {
  suggest: number;
  decide: DecideCategorySetupRequest[];
  switched: string[];
}

const test = base.extend<{
  openApp: (path: string, scenario?: Scenario) => Promise<Calls>;
}>({
  openApp: async ({ context, page, auditOrigin }, provide) => {
    const unexpected: string[] = [];
    await provide(async (path, scenario = {}) => {
      const { role = "tenant_admin", suggestStatus = 200, superAdmin = false } = scenario;
      const calls: Calls = { suggest: 0, decide: [], switched: [] };
      let activeTenant = scenario.startWithoutTenant ? null : HOME_TENANT;
      let decided: "applied" | "skipped" | null = null;
      const me = (): MeResponse => ({
        user: {
          id: "user-1",
          full_name: "Deneme",
          email: "deneme@ornek.com",
          is_super_admin: superAdmin,
        },
        active_context: activeTenant
          ? {
              tenant_id: activeTenant,
              tenant_name: activeTenant === HOME_TENANT ? "Örnek Kurum" : "Bekleyen Kurum",
              tenant_slug: activeTenant === HOME_TENANT ? "ornek" : "bekleyen",
              role,
              language: "tr",
            }
          : { tenant_id: null, tenant_name: null, tenant_slug: null, role: null, language: "tr" },
        available_tenants: [],
      });
      const job = (): BatchJob =>
        decided
          ? {
              ...queuedJob,
              status: "processing",
              processed_rows: 200,
              awaiting_category_setup: false,
            }
          : queuedJob;
      // Süper yönetici senaryosunda veri yalnız geçilen kurumda bekler.
      const elsewhere = (): boolean => superAdmin && activeTenant !== WAITING_TENANT;
      const setup = (): CategorySetupResponse => ({
        status: elsewhere() ? "skipped" : (decided ?? "pending"),
        can_decide: superAdmin || role === "tenant_admin",
        categories: [
          {
            code: "kargo",
            label_tr: "Kargo / Lojistik",
            label_en: "Shipping",
            is_global: true,
            is_enabled: true,
          },
          {
            code: "teknik_destek",
            label_tr: "Teknik Destek",
            label_en: null,
            is_global: true,
            is_enabled: true,
          },
          {
            code: "urun",
            label_tr: "Ürün",
            label_en: "Product",
            is_global: true,
            is_enabled: true,
          },
          {
            code: "diger",
            label_tr: "Diğer",
            label_en: "Other",
            is_global: true,
            is_enabled: true,
          },
        ],
        subcategories: [
          {
            code: "teslimat",
            label_tr: "Teslimat",
            primary_category_code: "kargo",
            is_active: true,
          },
          {
            code: "baglanti",
            label_tr: "Bağlantı",
            primary_category_code: "teknik_destek",
            is_active: true,
          },
          { code: "paket", label_tr: "Ambalaj", primary_category_code: "urun", is_active: true },
          {
            code: "genel_yorum",
            label_tr: "Genel yorum",
            primary_category_code: "diger",
            is_active: true,
          },
          {
            code: "baska_marka_konu_disi",
            label_tr: "Başka marka ya da konu dışı",
            primary_category_code: "diger",
            is_active: true,
          },
        ],
        pending_batches:
          decided || elsewhere() || scenario.queueCleared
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
        if (path === "/auth/me") return route.fulfill({ json: me() });
        if (path === "/auth/switch-tenant" && method === "POST") {
          activeTenant = (request.postDataJSON() as { tenant_id: string }).tenant_id;
          calls.switched.push(activeTenant);
          return route.fulfill({ json: {} });
        }
        if (path === "/admin/tenants" && method === "GET")
          return route.fulfill({ json: { tenants: [] } });
        if (path === "/admin/category-setup/pending" && method === "GET")
          return route.fulfill({
            json: {
              tenants: [
                ...(decided
                  ? []
                  : [
                      {
                        tenant_id: WAITING_TENANT,
                        name: "Bekleyen Kurum",
                        slug: "bekleyen",
                        waiting_batches: 1,
                        waiting_rows: queuedJob.total_rows,
                        waiting_since: queuedJob.created_at,
                      },
                    ]),
                {
                  tenant_id: "kurum-3",
                  name: "Verisiz Kurum",
                  slug: "verisiz",
                  waiting_batches: 0,
                  waiting_rows: 0,
                  waiting_since: null,
                },
              ],
            },
          });
        if (path === "/tenants/me/onboarding/category-setup" && method === "GET" && activeTenant)
          return route.fulfill({ json: setup() });
        if (path === "/tenants/me/onboarding/suggest-categories" && method === "POST") {
          calls.suggest += 1;
          if (suggestStatus !== 200)
            return route.fulfill({
              status: suggestStatus,
              json: { detail: { code: "no_llm_credentials", message: "Anahtar yok." } },
            });
          return route.fulfill({ json: suggestion });
        }
        if (path === "/tenants/me/onboarding/category-setup/decide" && method === "POST") {
          const body = request.postDataJSON() as DecideCategorySetupRequest;
          calls.decide.push(body);
          decided = body.outcome;
          return route.fulfill({ json: { status: decided, released_batches: [JOB_ID] } });
        }
        if (path === "/tenants/me/analyze/batch" && method === "GET")
          return route.fulfill({ json: { jobs: [job()], total: 1 } });
        if (path === `/tenants/me/analyze/batch/${JOB_ID}` && method === "GET")
          return route.fulfill({ json: job() });
        if (path === `/tenants/me/analyze/batch/${JOB_ID}/progress` && method === "GET") {
          return route.fulfill({
            contentType: "text/event-stream",
            body: `event: progress\ndata: ${JSON.stringify({ status: job().status })}\n\n`,
          });
        }
        if (path === "/tenants/me/categories")
          return route.fulfill({
            json: {
              categories: [
                { id: "g1", code: "kargo", label_tr: "Kargo / Lojistik", is_global: true },
                { id: "g2", code: "teknik_destek", label_tr: "Teknik Destek", is_global: true },
              ],
            },
          });
        unexpected.push(`${method} ${path}${url.search}`);
        return route.fulfill({ status: 501, json: { detail: "Beklenmeyen istek" } });
      });
      await page.goto(`${auditOrigin}${path}`);
      return calls;
    });
    expect(unexpected, "Beklenmeyen API istekleri").toEqual([]);
  },
});

test.describe("ilk analiz kategori kapısı", () => {
  // Sayfalar ilk istekte derlenir; senaryoların bekleme süresini yemesin.
  test.beforeAll(async ({ auditOrigin }, testInfo) => {
    testInfo.setTimeout(180_000);
    for (const path of ["/analyze/upload", "/analyze/upload/history", "/admin/tenants"]) {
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
    await expect(page.getByText("Burs Süreci").first()).toBeVisible();
    await expect(page.getByText("yaklaşık %34")).toBeVisible();
    await expect(
      page.getByText("analiz bekleyen verinizden alınan 100 örnek mesaja"),
    ).toBeVisible();
    await expect(page.getByText("Teknik Destek (yaklaşık %17)")).toBeVisible();
    // Sihirbaz kapıyı sayfa içinde gösterir; üst şerit tekrar etmez.
    await expect(page.getByText("İlk analiz kategori onayı bekliyor")).toHaveCount(0);
    expect(calls.suggest).toBe(1);

    const other = page.getByRole("checkbox", { name: /Diğer/ });
    await expect(other).toBeChecked();
    await expect(other).toBeDisabled();
    await expect(page.getByRole("checkbox", { name: /Kargo/ })).not.toBeChecked();
    await page.getByRole("checkbox", { name: "Ürün" }).uncheck();
    await expect(page.getByRole("checkbox", { name: "Ambalaj" })).toBeDisabled();
    await page.getByRole("checkbox", { name: "Genel yorum" }).uncheck();
    await page.getByLabel("Ana kategori adı").fill("Üyelik");
    await page.getByLabel("Açıklama (isteğe bağlı)").fill("Üyelik işlemleri");
    await page.getByRole("button", { name: "Ana kategori ekle" }).click();
    await expect(page.getByLabel("Üst kategori")).toHaveValue("uyelik");
    await page.getByLabel("Alt kategori adı").fill("Kayıt");
    await page.getByRole("button", { name: "Alt kategori ekle" }).click();
    await expect(page.getByText("4 ana kategori ve 3 alt kategori seçildi")).toBeVisible();
    await expect(page.locator("[data-sonner-toast]")).toHaveCount(0, { timeout: 10_000 });
    for (const width of [1280, 375]) {
      await page.setViewportSize({ width, height: width === 375 ? 2070 : 1450 });
      await page.evaluate(() => document.fonts.ready);
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(
        width,
      );
      expect(
        await page
          .locator("fieldset")
          .first()
          .evaluate((el) => el.scrollWidth - el.clientWidth),
      ).toBeLessThanOrEqual(1);
      expect(
        await page
          .locator("main")
          .last()
          .evaluate((el) => el.scrollWidth - el.clientWidth),
      ).toBeLessThanOrEqual(1);
      await page.screenshot({
        path: `test-results/category-gate-${width}.png`,
        animations: "disabled",
        fullPage: true,
      });
    }
    await page.getByRole("button", { name: "Seçilenleri uygula ve analizi başlat" }).click();

    await expect(page.getByText("Adım 3 — İlerleme")).toBeVisible();
    await expect(page.getByText("Adım 3 — Kategoriler")).toHaveCount(0);
    expect(calls.decide).toEqual([
      {
        outcome: "applied",
        selection: {
          enabled_category_codes: ["teknik_destek", "diger"],
          active_subcategory_codes: ["baglanti", "baska_marka_konu_disi"],
          top_categories: [
            {
              code: "burs_sureci",
              label_tr: "Burs Süreci",
              description: "Burs başvurusu ve sonucu.",
            },
            { code: "uyelik", label_tr: "Üyelik", description: "Üyelik işlemleri" },
          ],
          subcategories: [{ code: "kayit", label_tr: "Kayıt", primary_category_code: "uyelik" }],
        },
      },
    ]);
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
    expect(calls.decide).toEqual([{ outcome: "skipped" }]);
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
    await expect(dialog.getByText("Burs Süreci").first()).toBeVisible();

    await dialog.getByRole("button", { name: "Varsayılan kategorilerle devam et" }).click();

    await expect(page.getByText("İlk analiz kategori onayı bekliyor")).toHaveCount(0);
    expect(calls.decide).toEqual([{ outcome: "skipped" }]);
  });

  test("süper yönetici bekleyen kurumu listede görür, kuruma geçip kararı verir", async ({
    page,
    openApp,
  }) => {
    const calls = await openApp("/admin/tenants", { superAdmin: true });

    const card = page.getByRole("region", { name: "Kategori onayı bekleyen kurumlar" });
    const waitingRows = card.getByRole("listitem");
    await expect(waitingRows).toHaveCount(1);
    await expect(waitingRows.getByText("Bekleyen Kurum", { exact: true })).toBeVisible();
    await expect(card.getByText("854 kayıt (1 aktarım)")).toBeVisible();
    await expect(card.getByText(/Henüz verisi olmayan kurumlar.*Verisiz Kurum/)).toBeVisible();
    // Etkin kurumun kararı verilmiş: kendi şeridi yok.
    await expect(page.getByText("İlk analiz kategori onayı bekliyor")).toHaveCount(0);

    await card.getByRole("button", { name: "Kuruma geç ve incele" }).click();

    const dialog = page.getByRole("dialog");
    await expect(dialog.getByText("Burs Süreci").first()).toBeVisible();
    await expect(dialog.getByRole("checkbox", { name: "Ürün" })).toBeChecked();
    expect(calls.switched).toEqual([WAITING_TENANT]);
    expect(calls.suggest).toBe(1);

    await dialog.getByRole("button", { name: "Varsayılan kategorilerle devam et" }).click();

    await expect(waitingRows).toHaveCount(0);
    await expect(card.getByText("Şu an verisi bekleyen kurum yok.")).toBeVisible();
    expect(calls.decide).toEqual([{ outcome: "skipped" }]);
  });

  test("etkin kurumu olmayan süper yönetici listeden kuruma geçip seçimi tek istekte kaydeder", async ({
    page,
    openApp,
  }) => {
    const calls = await openApp("/admin/tenants", { superAdmin: true, startWithoutTenant: true });
    const card = page.getByRole("region", { name: "Kategori onayı bekleyen kurumlar" });
    await card.getByRole("button", { name: "Kuruma geç ve incele" }).click();

    const dialog = page.getByRole("dialog");
    await expect(dialog.getByText("Burs Süreci").first()).toBeVisible();
    await dialog.getByRole("checkbox", { name: "Ürün" }).uncheck();
    await dialog.getByRole("button", { name: "Seçilenleri uygula ve analizi başlat" }).click();

    await expect(card.getByText("Şu an verisi bekleyen kurum yok.")).toBeVisible();
    expect(calls.switched).toEqual([WAITING_TENANT]);
    expect(calls.decide).toEqual([
      {
        outcome: "applied",
        selection: {
          enabled_category_codes: ["teknik_destek", "diger"],
          active_subcategory_codes: ["baglanti", "genel_yorum", "baska_marka_konu_disi"],
          top_categories: [
            {
              code: "burs_sureci",
              label_tr: "Burs Süreci",
              description: "Burs başvurusu ve sonucu.",
            },
          ],
          subcategories: [],
        },
      },
    ]);
  });

  test("listede görünse de bekleyen verisi kalmayan kurum için öneri istenmez", async ({
    page,
    openApp,
  }) => {
    const calls = await openApp("/admin/tenants", {
      superAdmin: true,
      startWithoutTenant: true,
      queueCleared: true,
    });
    const setup = page.waitForResponse("**/mock-api/tenants/me/onboarding/category-setup");
    await page.getByRole("button", { name: "Kuruma geç ve incele" }).click();
    await (await setup).finished();
    await expect(page.getByRole("button", { name: "Önerileri incele" })).toBeVisible();
    expect(calls.switched).toEqual([WAITING_TENANT]);
    await expect(page.getByRole("dialog")).toHaveCount(0);
    expect(calls.suggest).toBe(0);
    expect(calls.decide).toEqual([]);
  });
});
