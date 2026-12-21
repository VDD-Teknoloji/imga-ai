import type { Locator, Page } from "@playwright/test";

import type { JourneyDistribution } from "@/hooks/use-journey";
import type { RootCauseOverviewCard } from "@/hooks/use-root-cause-overview";
import type { MeResponse, SentimentByCategoryResponse, SentimentDistResponse } from "@/lib/types";

import { test as base, expect } from "./digital-audits-browser";

const dates = { date_from: "2026-09-20", date_to: "2026-12-19" };
const period = "Dönem: 20 Eyl 2026 – 19 Ara 2026";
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
    role: "viewer",
    language: "tr",
  },
  available_tenants: [],
};

const sentiment: SentimentDistResponse = {
  total: 100,
  data: [
    { label: "POZITIF", count: 4, percentage: 4, avg_score: 0.8 },
    { label: "NÖTR", count: 18, percentage: 18, avg_score: 0 },
    { label: "NEGATIF", count: 78, percentage: 78, avg_score: -0.8 },
  ],
};

const chart: SentimentByCategoryResponse = {
  categories: ["kargo", "iade", "teknik_destek"],
  category_labels_tr: ["Kargo", "İade", "Teknik Destek"],
  sentiments: ["POZITIF", "NÖTR", "NEGATIF"],
  matrix: [
    [1, 3, 5],
    [1, 3, 4],
    [5, 15, 2],
  ],
  totals_by_category: [9, 8, 22],
  totals_by_sentiment: [7, 21, 11],
};

function category(code: string, negative: number, total: number): RootCauseOverviewCard {
  return {
    primary_category_code: code,
    negative_count: negative,
    category_total: total,
    window_negative_total: 21,
    window_from: dates.date_from,
    window_to: dates.date_to,
    share_pct: (negative / 21) * 100,
    perspective_code: null,
    can_generate: false,
    analysis: null,
  };
}

const journey: JourneyDistribution = {
  total: 95,
  stages: [
    { stage: "kesif", total: 4, negatif: 2 },
    { stage: "degerlendirme", total: 8, negatif: 6 },
    { stage: "satin_alma", total: 11, negatif: 10 },
    { stage: "teslimat", total: 22, negatif: 18 },
    { stage: "kullanim", total: 12, negatif: 9 },
    { stage: "destek", total: 30, negatif: 25 },
    { stage: "sadakat", total: 0, negatif: 0 },
    { stage: "ayrilma", total: 8, negatif: 6 },
  ],
  atanmamis: { total: 5, negatif: 2 },
};

const responses = {
  "/auth/me": me,
  "/tenants/me/onboarding/category-setup": {
    status: "not_required",
    can_decide: false,
    pending_batches: [],
  },
  "/tenants/me/analyze/batch": { jobs: [], total: 0 },
  "/tenants/me/profile": { industry: "retail" },
  "/tenants/me/categories": { categories: [] },
  "/tenants/me/trend-alerts": [],
  "/tenants/me/operations/summary": {
    facts_coverage: { sla_resolution: 0, sla_first_response: 0 },
  },
  "/tenants/me/executive/overview": { last_data_at: "2026-12-19T10:00:00Z", trend: null },
  "/tenants/me/analytics/sentiment-distribution": sentiment,
  "/tenants/me/analytics/sentiment-by-category": chart,
  "/tenants/me/analytics/experience-distribution": {
    dijital: { total: 40, negatif: 30 },
    operasyonel: { total: 60, negatif: 48 },
    atanmamis: { total: 0, negatif: 0 },
  },
  "/tenants/me/analytics/journey-distribution": journey,
  "/tenants/me/reviews/summary": {
    total: 100,
    content_types: { escalation: 3 },
    quality: { clean: 100, duplicate: 0, empty: 0, meaningless: 0, informational: 0 },
    question_count: 0,
    viral_negative_count: 0,
    sources: [{ value: "twitter", count: 100 }],
    daily: [],
  },
  "/tenants/me/insights/root-cause/overview": {
    cards: [category("kargo", 5, 9), category("iade", 4, 8), category("teknik_destek", 2, 22)],
  },
};

const test = base.extend<{ openHome: (withOffTopic?: boolean) => Promise<void> }>({
  openHome: async ({ context, page, auditOrigin }, provide) => {
    const unexpected: string[] = [];
    await provide(async (withOffTopic = false) => {
      await page.clock.setFixedTime(new Date("2026-12-19T12:00:00Z"));
      await page.emulateMedia({ reducedMotion: "reduce" });
      await context.route("**/*", async (route) => {
        const request = route.request();
        const url = new URL(request.url());
        if (url.origin === auditOrigin && request.method() === "GET") {
          if (url.pathname === "/favicon.ico") return route.fulfill({ status: 204 });
          if (url.pathname.startsWith("/mock-api/")) {
            const path = url.pathname.slice("/mock-api".length);
            if (
              withOffTopic &&
              path === "/tenants/me/reviews/summary" &&
              url.searchParams.get("include_flagged") !== "false"
            ) {
              const summary = responses[path];
              return route.fulfill({
                json: {
                  ...summary,
                  total: 110,
                  quality: { ...summary.quality, off_topic: 10 },
                  question_count: 10,
                },
              });
            }
            if (Object.hasOwn(responses, path)) {
              return route.fulfill({ json: responses[path as keyof typeof responses] });
            }
          } else if (
            url.pathname === "/" ||
            url.pathname.startsWith("/_next/") ||
            url.pathname.startsWith("/__nextjs")
          ) {
            return route.continue();
          }
        }
        unexpected.push(`${request.method()} ${url}`);
        return route.abort();
      });
      await page.goto(`${auditOrigin}/?${new URLSearchParams(dates)}`);
    });
    expect(unexpected, "Beklenmeyen istekler").toEqual([]);
  },
});

async function bounds(locator: Locator) {
  await expect(locator).toBeVisible();
  const box = await locator.boundingBox();
  if (!box) throw new Error(`Konum ölçülemedi: ${locator}`);
  return box;
}

async function expectArchiveLink(link: Locator, filters: Record<string, string>) {
  await expect(link).toBeVisible();
  const url = new URL(await link.evaluate((a: HTMLAnchorElement) => a.href));
  expect(url.pathname).toBe("/reviews");
  expect(Object.fromEntries(url.searchParams)).toEqual({ ...dates, ...filters });
}

// AppShell içinde yalnız içerik bölmesi kayar. fullPage tek başına bu bölmeyi genişletmez.
async function captureHome(page: Page) {
  const viewport = page.viewportSize()!;
  const height = await page
    .getByRole("main")
    .evaluate((main) => Math.ceil(main.getBoundingClientRect().top + main.scrollHeight));
  await page.setViewportSize({ width: viewport.width, height });
  await page.evaluate(async () => {
    await document.fonts.ready;
    await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  });
  await page.screenshot({
    path: `test-results/home-${viewport.width}.png`,
    fullPage: true,
    animations: "disabled",
  });
  await page.setViewportSize(viewport);
}

test.describe("ana sayfa", () => {
  test.beforeAll(async ({ auditOrigin }, testInfo) => {
    testInfo.setTimeout(180_000);
    const response = await fetch(`${auditOrigin}/`);
    if (!response.ok) throw new Error(`Ana sayfa derlenemedi (${response.status}).`);
  });

  test("veri kalitesi seçimi yönetici özeti, kök neden ve yorum sayılarını birlikte yeniler", async ({
    page,
    openHome,
  }) => {
    const paths = [
      "/tenants/me/executive/overview",
      "/tenants/me/insights/root-cause/overview",
      "/tenants/me/operations/summary",
    ];
    const requests = new Map<string, string | null>();
    page.on("request", (request) => {
      const url = new URL(request.url());
      const path = url.pathname.slice("/mock-api".length);
      if (paths.includes(path)) requests.set(path, url.searchParams.get("include_flagged"));
    });
    await openHome(true);
    const flags = () => paths.map((path) => requests.get(path));
    await expect.poll(flags).toEqual([null, null, null]);
    const quality = page.getByRole("region", { name: "Veri kalitesi koçu" });
    const questions = page.getByRole("region", { name: "Müşteri soruları" });
    await expect(quality).toContainText("%9 kadarı boş, anlamsız, kopya veya konu dışı (10 yorum)");
    await expect(page.getByText("3 yorumda resmî şikâyet veya dava tehdidi var")).toBeVisible();
    await expect(questions).toHaveCount(0);
    await page.getByRole("switch", { name: "Düşük kaliteli veriyi dahil et" }).click();
    await expect.poll(flags).toEqual(["true", "true", "true"]);
    await expect(questions).toContainText("Müşterileriniz 10 soru sordu.");
    await expect(quality).toContainText("konu dışı (10 yorum)");
    await expect(page).toHaveURL(/include_flagged=1/);
  });

  test("dönem, deneyim skoru, tehdit ve yolculuk bağlantıları masaüstü ve mobilde", async ({
    page,
    openHome,
  }) => {
    await page.setViewportSize({ width: 1280, height: 900 });
    await openHome();
    const hero = page.getByRole("region", { name: "Müşteri memnuniyet durumu" });
    const headline = hero.getByRole("heading");
    await expect(headline).toHaveText("Yaklaşık 4 yorumdan 3'ü olumsuz (%78).");
    await expect(headline).not.toContainText(/şikâyet/i);
    await expect(hero.getByText("13", { exact: true })).toBeVisible();

    const primary = hero.getByRole("link", { name: "Olumsuz yorumları incele" });
    const actions = primary.locator("..");
    const sentence = "3 yorumda resmî şikâyet veya dava tehdidi var";
    const notice = actions.getByText(sentence, { exact: true });
    const threatLink = actions.getByRole("link", { name: "Tehdit içeren yorumları gör" });
    await expect(page.getByText(sentence)).toHaveCount(1);
    await expectArchiveLink(threatLink, { content_types: "escalation" });
    const button = await bounds(primary);
    const message = await bounds(notice);
    const link = await bounds(threatLink);
    expect(message.x).toBeGreaterThanOrEqual(button.x + button.width);
    expect(link.x).toBeGreaterThanOrEqual(button.x + button.width);
    expect(message.y).toBeLessThan(button.y + button.height);
    expect(link.y + link.height).toBeGreaterThan(button.y);

    const causes = page.getByRole("region", { name: "Kök neden ve önerilen aksiyonlar" });
    await expect(causes.getByRole("heading")).toHaveText("En çok olumsuz yorum alan 3 kategori");
    await expect(causes.getByText(period, { exact: true })).toBeVisible();
    await expect(causes.getByRole("link").first()).toHaveAttribute(
      "href",
      /primary_categories=kargo/,
    );
    const firstCard = causes.getByText("Kargo", { exact: true }).locator("../..");
    await expect(
      firstCard.getByText("Olumsuz yorumların %24'ü burada (21 olumsuz yorumun 5'i)", {
        exact: true,
      }),
    ).toBeVisible();
    await expect(
      firstCard.getByText("Bu kategorideki 9 yorumun 5'i olumsuz (%56)", { exact: true }),
    ).toBeVisible();

    const categories = page.getByRole("region", { name: "Kategorilere göre memnuniyet" });
    await expect(categories.getByText(period, { exact: true })).toBeVisible();
    await expect(categories.getByText("Olumsuz oranı en yüksek kategoriler üstte")).toBeVisible();
    await expect(categories.getByText("22 yorum · 2 olumsuz (%9)", { exact: true })).toBeVisible();

    const heading = "Yorumlar müşteri yolculuğunun hangi adımında?";
    const stages = page.getByRole("region", { name: heading });
    await expect(stages.getByRole("heading")).toHaveText(heading);
    const rows = stages.getByRole("listitem");
    await expect(rows).toHaveCount(8);
    await expect(rows).toContainText([
      "Keşif",
      "Değerlendirme",
      "Satın alma",
      "Teslimat",
      "Kullanım",
      "Destek",
      "Sadakat",
      "Ayrılma",
    ]);
    const empty = rows.filter({ hasText: "Sadakat" });
    await expect(empty).toContainText("0 yorum · 0 olumsuz");
    await expect(empty.getByRole("link")).toHaveCount(0);
    await expect(stages.getByText("Adımı belirlenemeyen: 5 yorum")).toBeVisible();
    const delivery = rows.filter({ hasText: "Teslimat" });
    const filters = { journey_stages: "teslimat", include_flagged: "false" };
    await expectArchiveLink(delivery.getByRole("link", { name: /22 yorum/ }), filters);
    await expectArchiveLink(delivery.getByRole("link", { name: /18 olumsuz/ }), {
      ...filters,
      sentiment_labels: "NEGATIF",
    });
    await captureHome(page);

    await hero.getByRole("button", { name: "Nasıl hesaplandı?" }).click();
    const popover = page.getByRole("dialog", { name: "Deneyim skoru nasıl hesaplandı?" });
    await expect(popover.getByRole("listitem")).toHaveText([
      "Olumlu yorumlardan olumsuzları çıkarırız: 4 − 78 = −74",
      "Toplam yoruma böleriz: −74 ÷ 100 = −0,74",
      "0–100 ölçeğine taşırız: (−0,74 + 1) × 50 = 13",
    ]);
    await page.screenshot({ path: "test-results/home-score-popover.png", animations: "disabled" });
    await page.keyboard.press("Escape");
    await expect(popover).toBeHidden();

    await page.setViewportSize({ width: 375, height: 812 });
    const mobileButton = await bounds(primary);
    expect((await bounds(notice)).y).toBeGreaterThanOrEqual(mobileButton.y + mobileButton.height);
    expect((await bounds(threatLink)).y).toBeGreaterThanOrEqual(
      mobileButton.y + mobileButton.height,
    );
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(
      375,
    );
    expect(await page.getByRole("main").evaluate((main) => main.scrollWidth)).toBeLessThanOrEqual(
      375,
    );
    await captureHome(page);
  });
});
