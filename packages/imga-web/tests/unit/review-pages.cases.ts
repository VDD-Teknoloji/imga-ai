import type { Page, Route } from "@playwright/test";

import type { PeriodComparisonResponse } from "@/hooks/use-period-comparison";
import type { CustomerCandidates } from "@/lib/intelligence-types";
import type { ExecutiveBriefing, MeResponse, UserTenantRole } from "@/lib/types";

import { test as base, expect } from "./digital-audits-browser";

const months = "a_from=2026-06-01&a_to=2026-06-30&b_from=2026-07-01&b_to=2026-07-31";
const windowQuery = "date_from=2026-11-20&date_to=2026-12-19";
const categories = [
  { code: "kargo", label_tr: "Teslimat" },
  { code: "urun", label_tr: "Ürün kalitesi" },
  { code: "destek", label_tr: "Müşteri desteği" },
  { code: "odeme", label_tr: "Ödeme" },
];

const comparison: PeriodComparisonResponse = {
  period_a: {
    date_from: "2026-06-01",
    date_to: "2026-06-30",
    total_reviews: 120,
    avg_sentiment_score: -0.214,
    sentiment_counts: { NEGATIF: 38, NÖTR: 49, POZITIF: 33 },
    category_counts: { kargo: 48, urun: 36, destek: 24, odeme: 12 },
    nps: {
      score: 20,
      total_count: 60,
      promoter_count: 27,
      passive_count: 18,
      detractor_count: 15,
      coverage_percent: 50,
    },
    experience: {
      dijital: { total: 50, negatif: 12 },
      operasyonel: { total: 64, negatif: 24 },
      atanmamis: { total: 6, negatif: 2 },
    },
  },
  period_b: {
    date_from: "2026-07-01",
    date_to: "2026-07-31",
    total_reviews: 95,
    avg_sentiment_score: -0.226,
    sentiment_counts: { NEGATIF: 39, NÖTR: 30, POZITIF: 26 },
    category_counts: { kargo: 19, urun: 19, destek: 33, odeme: 24 },
    nps: {
      score: 10,
      total_count: 50,
      promoter_count: 20,
      passive_count: 15,
      detractor_count: 15,
      coverage_percent: 52.63,
    },
    experience: {
      dijital: { total: 45, negatif: 23 },
      operasyonel: { total: 46, negatif: 15 },
      atanmamis: { total: 4, negatif: 1 },
    },
  },
  delta: {
    total_reviews_diff: -25,
    total_reviews_direction: "down",
    nps_score_diff: -10,
    nps_direction: "down",
    avg_sentiment_score_diff: -0.012,
    avg_sentiment_direction: "down",
    sentiment_pct_point_diff: { NEGATIF: 9.39, NÖTR: -9.25, POZITIF: -0.13 },
    category_pct_point_diff: { kargo: -20, urun: -10, destek: 14.74, odeme: 15.26 },
  },
};

const headline =
  "Olumsuz yorumların payı yükseldi. En çok tekrarlanan konu, " +
  "TeslimatSonrasıMüşteriDeneyimiDeğerlendirmeVeGeriBildirimSürecininİyileştirilmesi " +
  "başlığı altında incelenen iade taleplerine verilen yanıtların gecikmesi oldu.";

function storedBriefing(empty: boolean): ExecutiveBriefing {
  return {
    id: "ozet-1",
    period: "quarter",
    date_from: "2026-09-20",
    date_to: "2026-12-19",
    headline: empty ? "Dönem özeti" : headline,
    batch_id: null,
    model_name: "test",
    token_usage: null,
    generated_at: "2026-12-19T12:00:00Z",
    kpi_changes: (
      [
        { metric: "Toplam Yorum", current: 24, previous: 31, change_pct: -22.6, direction: "down" },
        {
          metric: "Ortalama Duygu",
          current: -0.21,
          previous: -0.15,
          change_pct: 40,
          direction: "up",
        },
        {
          metric: "Negatif Yorum Oranı",
          current: 0.25,
          negative_count: 6,
          previous: 0.2,
          change_pct: 25,
          direction: "up",
        },
      ] satisfies ExecutiveBriefing["kpi_changes"]
    ).map((row) =>
      empty
        ? {
            ...row,
            current: 0,
            negative_count: undefined,
            current_has_data: false,
            change_pct: null,
            direction: "flat",
          }
        : row,
    ),
    critical_insights: empty
      ? []
      : ["İade taleplerine geç yanıt verilmesi 4 olumsuz yorumda dile getirildi."],
    top_actions: [],
  };
}

const candidates: CustomerCandidates["items"] = [
  {
    external_id: "ms-101",
    review_count: 3,
    negative_count: 2,
    churn_intent_count: 1,
    last_review_date: "2026-12-12T12:00:00Z",
  },
  {
    external_id: "ms-102",
    review_count: 2,
    negative_count: 1,
    churn_intent_count: 1,
    last_review_date: "2026-12-16T12:00:00Z",
  },
  {
    external_id: "ms-103",
    review_count: 5,
    negative_count: 4,
    churn_intent_count: 0,
    last_review_date: "2026-12-18T12:00:00Z",
  },
];

const pages = {
  compare: `/compare?${months}`,
  briefing: "/executive-briefing",
  churn: `/churn?${windowQuery}`,
};

type Scenario = { role?: UserTenantRole; empty?: boolean };

const test = base.extend<{
  openPage: (name: keyof typeof pages, scenario?: Scenario) => Promise<unknown[]>;
}>({
  openPage: async ({ context, page, auditOrigin }, provide) => {
    const unexpected: string[] = [];
    await provide(async (name, { role = "analyst", empty = false } = {}) => {
      const me: MeResponse = {
        user: {
          id: "user-1",
          full_name: "Test Kullanıcısı",
          email: "test@example.invalid",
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
      const briefing = storedBriefing(empty);
      const writes: unknown[] = [];
      const registered = new Set<string>();

      await context.route("**/*", async (route: Route) => {
        const request = route.request();
        const url = new URL(request.url());
        const isNext =
          url.pathname.startsWith("/_next/") ||
          url.pathname.startsWith("/__nextjs") ||
          request.headers().rsc === "1";
        if (
          url.origin === auditOrigin &&
          !url.pathname.startsWith("/mock-api/") &&
          (isNext || !["fetch", "xhr"].includes(request.resourceType()))
        )
          return route.continue();
        unexpected.push(`${request.method()} ${url.pathname}${url.search}`);
        return route.fulfill({ status: 501, json: { detail: "Beklenmeyen istek" } });
      });
      await context.route("**/mock-api/**", async (route: Route) => {
        const request = route.request();
        const url = new URL(request.url());
        const path = url.pathname.replace("/mock-api", "");
        if (request.method() === "GET") {
          if (path === "/auth/me") return route.fulfill({ json: me });
          if (path === "/tenants/me/onboarding/category-setup")
            return route.fulfill({
              json: { status: "skipped", can_decide: false, pending_batches: [] },
            });
          if (name === "compare") {
            if (path === "/tenants/me/categories") return route.fulfill({ json: { categories } });
            if (
              path === "/tenants/me/analytics/period-comparison" &&
              url.searchParams.toString() === months
            )
              return route.fulfill({ json: comparison });
          }
          if (name === "briefing") {
            if (path === "/tenants/me/llm-credentials")
              return route.fulfill({ json: [{ id: "llm-1", is_active: true }] });
            if (path === "/tenants/me/executive-briefings")
              return route.fulfill({ json: [briefing] });
            if (path === `/tenants/me/executive-briefings/${briefing.id}`)
              return route.fulfill({ json: briefing });
          }
        }
        if (name === "churn") {
          const customers = "/tenants/me/intelligence/customers";
          if (path === customers && request.method() === "GET") {
            const items = [...registered].map((id) => ({
              profile: {
                external_id: id,
                name: id,
                observed_on: "2026-12-19",
                segment: "",
                outcome: "open",
              },
              risk: { score: 25, band: "watch", data_status: "sufficient" },
              journey: { latest_stage: "ayrilma", churn_intent: 1, stages: { ayrilma: 1 } },
              revision: 1,
            }));
            return route.fulfill({
              json: {
                items,
                total: items.length,
                account_count: items.length,
                counts: { watch: items.length },
                page: 1,
                page_size: 25,
                capacity: 5000,
              },
            });
          }
          if (
            path === customers + "/candidates" &&
            url.searchParams.get("suggested_only") === "true"
          ) {
            const remaining = candidates.filter((row) => !registered.has(row.external_id));
            if (request.method() === "GET") {
              const json: CustomerCandidates = {
                items: remaining,
                total: remaining.length,
                page: 1,
                page_size: 5,
                unlinked_churn_count: 7,
              };
              return route.fulfill({ json });
            }
            if (role !== "viewer" && request.method() === "POST") {
              const body = request.postDataJSON() as { external_ids?: string[] };
              writes.push(body);
              const created = remaining
                .filter((row) => body.external_ids?.includes(row.external_id))
                .map((row) => row.external_id);
              for (const id of created) registered.add(id);
              return route.fulfill({ json: { created, skipped: [] } });
            }
          }
        }
        return route.fallback();
      });
      await page.goto(`${auditOrigin}${pages[name]}`);
      return writes;
    });
    expect(unexpected, "Sahte API yanıtı tanımlanmamış istekler").toEqual([]);
  },
});

function card(page: Page, title: string) {
  return page
    .locator('[data-slot="card"]')
    .filter({ has: page.getByRole("heading", { name: title, exact: true }) });
}

async function screenshot(page: Page, name: string) {
  // AppShell içinde yalnız içerik paneli kayıyor. Görüntüye son satırı da dahil et.
  const main = page.getByRole("main");
  const height = await main.evaluate(async (el) => {
    await document.fonts.ready;
    // Sağ alttaki sabit hızlı işlem düğmesi son satırın üstüne gelmesin.
    return Math.ceil(el.getBoundingClientRect().top + el.scrollHeight) + 72;
  });
  const viewport = page.viewportSize()!;
  await page.setViewportSize({ ...viewport, height: Math.max(viewport.height, height) });
  await expect
    .poll(() => main.evaluate((el) => el.getBoundingClientRect().bottom <= window.innerHeight + 1))
    .toBe(true);
  await page.screenshot({
    path: `test-results/${name}-${viewport.width}.png`,
    fullPage: true,
    animations: "disabled",
    style: "nextjs-portal { display: none !important; }",
  });
}

test.describe("Yorumların dönem ve müşteri bazında incelenmesi", () => {
  test.use({
    viewport: { width: 1280, height: 900 },
    timezoneId: "Europe/Istanbul",
    contextOptions: { reducedMotion: "reduce" },
  });

  test.beforeAll(async ({ auditOrigin }, testInfo) => {
    testInfo.setTimeout(180_000);
    for (const path of Object.values(pages)) {
      const response = await fetch(`${auditOrigin}${path}`);
      if (!response.ok) throw new Error(`${path} derlenemedi (${response.status}).`);
    }
  });

  test("karşılaştırmada dönem adları, gösterilen değerler ve değişimler tutarlı", async ({
    page,
    openPage,
  }) => {
    await openPage("compare");
    const names = ["Haziran 2026", "Temmuz 2026"] as const;
    const metrics = page.getByRole("region", { name: "Dönem göstergeleri" });
    await expect(metrics).toBeVisible();
    for (const name of names) {
      const picker = page.getByRole("group", { name: `${name} için tarih seçimi` });
      await expect(picker.getByRole("heading", { name, exact: true })).toBeVisible();
      await expect(
        card(page, "Duygu dağılımı").getByRole("heading", { name, exact: true }),
      ).toBeVisible();
    }
    for (const title of ["Kategori dağılımı", "Deneyim dağılımı"]) {
      const columns = card(page, title).getByRole("columnheader");
      await expect(columns.nth(1)).toHaveText(names[0]);
      await expect(columns.nth(2)).toHaveText(names[1]);
    }
    const values = [
      ["Analiz edilen yorum", "120", "95", "25 yorum azaldı (%21)"],
      ["Ortalama duygu", "−0,21", "−0,23", "0,02 puan düştü"],
      ["Olumsuz yorum oranı", "%32", "%41", "9 puan arttı"],
      ["Net tavsiye skoru (NPS)", "20", "10", "10 puan düştü"],
    ] as const;
    for (const [label, first, second, change] of values) {
      const kpi = card(page, label);
      await expect(
        kpi.getByText(`Haziran 2026: ${first} → Temmuz 2026: ${second}`, { exact: true }),
      ).toBeVisible();
      await expect(kpi.getByText(change, { exact: true })).toBeVisible();
    }
    const labels = (heading: string) =>
      page
        .locator("section")
        .filter({ has: page.getByRole("heading", { name: heading, exact: true }) })
        .locator("li > span:first-child");
    const rising = labels("Payı en çok artan kategoriler");
    const falling = labels("Payı en çok azalan kategoriler");
    await expect(rising).toHaveText(["Ödeme", "Müşteri desteği"]);
    await expect(falling).toHaveText(["Teslimat", "Ürün kalitesi"]);
    const increased = new Set(await rising.allTextContents());
    expect((await falling.allTextContents()).filter((label) => increased.has(label))).toEqual([]);

    const body = page.locator("body");
    const periodLetter = /(?:Dönem|Period)\s+[AB]\b|\b[AB]:|(?:^|[\s"“])[AB](?=$|[\s"”])/m;
    expect(await body.innerText()).not.toMatch(periodLetter);
    expect(await body.ariaSnapshot()).not.toMatch(periodLetter);
    const ariaLabels = await page
      .locator("[aria-label]")
      .evaluateAll((elements) => elements.map((el) => el.getAttribute("aria-label")).join("\n"));
    expect(ariaLabels).not.toMatch(periodLetter);
    await screenshot(page, "compare");
  });

  test("375 pikselde tablolar sayfayı genişletmez", async ({ page, openPage }) => {
    await page.setViewportSize({ width: 375, height: 812 });
    await openPage("compare");
    await expect(page.getByRole("rowheader", { name: "Müşteri desteği" })).toBeVisible();
    const main = page.getByRole("main");
    const tables = main.locator('[data-slot="table-container"]');
    await expect(tables).toHaveCount(2);
    expect(
      await tables.evaluateAll((elements) =>
        elements.every(
          (el) => el.scrollWidth <= el.clientWidth || getComputedStyle(el).overflowX === "auto",
        ),
      ),
    ).toBe(true);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(
      375,
    );
    expect(await main.evaluate((el) => el.scrollWidth)).toBeLessThanOrEqual(375);
    await screenshot(page, "compare");
  });

  test("yönetici özetinde kapsam, olumsuz yorum sayısı ve uzun manşet görünür", async ({
    page,
    openPage,
  }) => {
    await openPage("briefing");
    const hero = page.getByRole("region", { name: "Brifing manşeti" });
    await expect(
      hero.getByText(
        "Bu özet, 20 Eyl 2026 – 19 Ara 2026 arasında sisteme alınmış 24 yorumun analizine dayanıyor.",
        { exact: true },
      ),
    ).toBeVisible();
    await expect(hero.getByText("%25 (24 yorumun 6'sı)", { exact: true })).toBeVisible();
    await expect(hero.getByText("önceki döneme göre +5 puan", { exact: true })).toBeVisible();
    await expect(hero.getByText("önceki dönem 31", { exact: true })).toBeVisible();
    const title = hero.getByRole("heading", { name: headline, exact: true });
    await expect(title).toBeVisible();
    const box = await title.evaluate(async (el) => {
      await document.fonts.ready;
      return {
        height: el.clientHeight,
        contentHeight: el.scrollHeight,
        width: el.clientWidth,
        contentWidth: el.scrollWidth,
      };
    });
    expect(box.contentHeight).toBe(box.height);
    expect(box.contentWidth).toBeLessThanOrEqual(box.width);
    await expect(title).not.toHaveCSS("text-overflow", "ellipsis");
    await expect(title).toHaveCSS("-webkit-line-clamp", "none");
    await screenshot(page, "briefing");
  });

  test("boş dönem sıfır duygu veya sıfır olumsuzluk oranı göstermez", async ({
    page,
    openPage,
  }) => {
    await openPage("briefing", { empty: true });
    const hero = page.getByRole("region", { name: "Brifing manşeti" });
    await expect(hero.getByText("veri yok", { exact: true })).toHaveCount(3);
    await expect(hero).not.toContainText("0,00");
    await expect(hero).not.toContainText("%0");
  });

  test("öneri eklenince listeye geçer, numarasız yorumlar arşivde aynı döneme bağlanır", async ({
    page,
    openPage,
  }) => {
    const writes = await openPage("churn");
    const panel = card(page, "Önerilen müşteriler");
    await expect(panel.getByRole("heading", { name: "Önerilen müşteriler" })).toBeVisible();
    const rows = panel.getByRole("listitem");
    await expect(rows).toHaveCount(3);
    const first = rows.filter({ hasText: "ms-101" });
    await expect(
      first.getByText("3 yorum · 2 olumsuz · 1 ayrılma ifadesi · son yorum 12 Ara 2026", {
        exact: true,
      }),
    ).toBeVisible();
    await expect(panel.getByRole("button", { name: "Tümünü ekle" })).toBeVisible();
    const unlinked = page.locator("section").filter({
      has: page.getByRole("heading", {
        name: "Müşteri numarası olmayan ayrılma yorumları",
        exact: true,
      }),
    });
    await expect(
      unlinked.getByText("20 Kas 2026 – 19 Ara 2026 · 7 ayrılma yorumu", { exact: true }),
    ).toBeVisible();
    const link = unlinked.getByRole("link", { name: "Yorumları arşivde aç" });
    await expect(link).toBeVisible();
    const archive = new URL((await link.getAttribute("href"))!, page.url());
    expect(archive.origin).toBe(new URL(page.url()).origin);
    expect(archive.pathname).toBe("/reviews");
    expect(Object.fromEntries(archive.searchParams)).toEqual({
      date_from: "2026-11-20",
      date_to: "2026-12-19",
      journey_stages: "ayrilma",
      without_customer_id: "true",
      include_flagged: "false",
    });
    const table = page.getByRole("table");
    const registered = table.getByRole("button", { name: "ms-101" });
    await expect(table).toBeVisible();
    await expect(registered).toHaveCount(0);
    const add = first.getByRole("button", { name: "Listeye ekle: ms-101" });
    await expect(add).toHaveText("Ekle");
    await screenshot(page, "churn");
    await add.click();
    await expect(rows).toHaveCount(2);
    await expect(first).toHaveCount(0);
    await expect(registered).toBeVisible();
    expect(writes).toEqual([{ external_ids: ["ms-101"] }]);
  });

  test("izleyici önerileri görür ancak müşteri ekleyemez", async ({ page, openPage }) => {
    await openPage("churn", { role: "viewer" });
    const panel = card(page, "Önerilen müşteriler");
    await expect(panel.getByRole("heading", { name: "Önerilen müşteriler" })).toBeVisible();
    await expect(panel.getByRole("listitem")).toHaveCount(3);
    await expect(panel.getByRole("button")).toHaveCount(0);
  });
});
