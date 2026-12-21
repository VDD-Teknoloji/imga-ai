import type { Page, Route } from "@playwright/test";

import type { AdminBatch } from "@/hooks/use-admin-batches";
import type { ReviewSummaryResponse } from "@/hooks/use-review-summary";
import type { XAuthorPreview, XBackfillRun } from "@/hooks/use-x-authors";
import type { BatchJob, MeResponse, ReviewDetail, ReviewListItem } from "@/lib/types";

import { test as base, expect } from "./digital-audits-browser";

const batchId = "00000000-0000-4000-8000-000000000001";
const date = "2026-12-19T09:00:00Z";
const tenant = "/tenants/me";
const admin = "/admin/tenants/kurum-1";
const pages = {
  form: "/analyze/twitter",
  summary: `/analyze/upload?batch_job_id=${batchId}`,
  reviews: "/reviews",
  detail: "/reviews/yorum-1",
  authors: `${admin}/data-connections`,
};

const author = "TestHesap_01";
const customer = `x-@${author.toLowerCase()}`;
const mentions = ["@TestDestek_01", "@TestBirim_02"];
const message = "Teslimat tarihi geçti, gönderinin nerede olduğunu öğrenmek istiyorum.";
const unavailable = "Bu gönderi artık X’te herkese açık değil.";
const notFound = "Bu gönderi artık X’te bulunamıyor.";

function review(number: number, handle: string, text: string): ReviewListItem {
  return {
    id: `yorum-${number}`,
    text,
    author_handle: handle,
    customer_external_id: `x-@${handle.toLowerCase()}`,
    is_employee: false,
    leading_mentions: number === 1 ? mentions : [],
    same_customer_count: handle === author ? 2 : 1,
    sentiment_label: "NEGATIF",
    sentiment_score: -0.6,
    primary_category: "kargo",
    primary_confidence: 0.95,
    decision: "skipped_mode",
    decision_reason: null,
    ticket_id: null,
    batch_job_id: batchId,
    source_type: "batch",
    source_url: `https://x.com/${handle}/status/${number}`,
    x_post_state: number === 1 ? "unavailable" : number === 2 ? "not_found" : null,
    analyzed_at: date,
    review_date: date,
    submitted_by_user_id: null,
    override_count: 0,
    company_perspective_code: null,
    company_perspective_label_tr: null,
    journey_stage: "teslimat",
  };
}

const first = review(1, author, message);
const reviews = [
  first,
  review(2, "TestHesap_02", "Gönderi takibinde üç gündür güncelleme yok."),
  review(3, author, "Teslimat yeniden ertelendi ve henüz yeni tarih bildirilmedi."),
];

const detail: ReviewDetail = {
  ...first,
  text_hash: "0".repeat(64),
  sentiment: { label: first.sentiment_label, score: -0.6, raw_score: -0.6, final_score: -0.6 },
  categorization: { primary: first.primary_category, primary_confidence: 0.95 },
  company_perspective: { code: null, label_tr: null },
  overrides_applied: [],
  auto_ticket_decision: first.decision,
  auto_ticket_decision_reason: null,
  nps_score: null,
  nps_category: null,
  source_meta: { like_count: 15, reply_count: 2 },
};

function reviewSummary(total: number): ReviewSummaryResponse {
  return {
    total,
    sentiment: { NEGATIF: total, POZITIF: 0, NÖTR: 0 },
    avg_sentiment_score: -0.6,
    nps: { promoter: 0, passive: 0, detractor: 0, with_nps: 0, score: null },
    sources: [{ value: "twitter", count: total }],
    categories: [{ code: "kargo", count: total, negative_count: total }],
    quality: { clean: total, duplicate: 0, empty: 0, informational: 0, meaningless: 0 },
    question_count: 0,
    journey_stages: { teslimat: total },
    top_questions: [],
    entered_by: [],
    daily: [{ date: "2026-12-19", count: total, negative: total }],
    ticket_linked: 0,
    viral_negative_count: 0,
  };
}

const batch: BatchJob = {
  job_id: batchId,
  status: "completed",
  file_name: "x-test.csv",
  file_size_bytes: 24000,
  text_column: "yorum",
  source_column: "kaynak",
  auto_create_tickets: false,
  total_rows: 90,
  processed_rows: 90,
  succeeded_rows: 90,
  failed_rows: 0,
  tickets_created: 0,
  duplicates_skipped: 0,
  error_summary: [],
  estimated_seconds: null,
  triggered_by_user_id: "test-1",
  started_at: date,
  completed_at: "2026-12-19T09:01:00Z",
  cancelled_at: null,
  created_at: date,
  import_meta: {
    provider: "x",
    endpoint: "all",
    query: '"örnek arama" lang:tr -is:retweet',
    period_days: 90,
    start_time: "2026-09-20T09:00:00Z",
    requested: 100,
    pages: 3,
    fetched: 240,
    distinct_authors: 80,
    dropped: {
      already_imported: 31,
      duplicate: 9,
      retweet: 11,
      too_short: 8,
      language: 7,
      collab: 4,
      relevance: 65,
      over_target: 3,
      invalid: 2,
      ai: 10,
    },
    accepted: 90,
    oldest_at: "2026-09-20T10:00:00Z",
    newest_at: date,
    estimated_cost_usd: 2,
    read_limit: 300,
    bound_reached: false,
    daily_limit_reached: false,
  },
};

function authorPreview(count: number): XAuthorPreview {
  return {
    count,
    customer_account_exists: true,
    items: Array.from({ length: Math.min(count, 200) }, (_, index) => ({
      id: `yorum-${index + 1}`,
      date,
      has_ticket: index === 0,
      source_url: `https://x.com/${author}/status/${index + 1}`,
      text: reviews[index % 2 === 0 ? 0 : 2]!.text + ` (Test kaydı ${index + 1})`,
    })),
  };
}

function backfill(checked: number): XBackfillRun {
  return {
    job_id: "test-is-1",
    status: "running",
    checked,
    resolved: checked - 5,
    unresolved: 4,
    not_found: 3,
    unavailable: 1,
    failed: 1,
    updated_at: checked === 100 ? date : "2026-12-19T09:00:30Z",
  };
}

type Calls = {
  writes: unknown[];
  list: (string | null)[];
  summary: (string | null)[];
};

function adminApi(calls: Calls) {
  let started = false;
  let count = 207;
  const source: AdminBatch = {
    id: batchId,
    file_name: "yorumlar.csv",
    total_rows: 120,
    succeeded_rows: 117,
    created_at: date,
    status: "completed",
    deleted_at: null,
  };
  const target = {
    ...source,
    id: "target",
    file_name: "güncel.xlsx",
    total_rows: 55,
    succeeded_rows: 55,
  };
  const running = {
    ...source,
    id: "running",
    file_name: "yeni.csv",
    status: "processing",
    succeeded_rows: 7,
  };
  return (route: Route, path: string, url: URL) => {
    const req = route.request();
    if (req.method() === "GET") {
      if (path === "/admin/tenants")
        return route.fulfill({ json: { tenants: [{ id: "kurum-1", name: "Örnek Kurum" }] } });
      if (path === pages.authors) return route.fulfill({ json: { items: [] } });
      if (path === `${admin}/batches`) return route.fulfill({ json: [running, target, source] });
      if (path === `${admin}/x-authors/backfill`)
        return route.fulfill({ json: started ? backfill(200) : null });
      if (path === `${admin}/reviews/by-author` && url.searchParams.get("handle") === author)
        return route.fulfill({ json: authorPreview(count) });
    }
    if (req.method() === "POST") {
      if (path === `${admin}/batches/${batchId}/remove` && !source.deleted_at) {
        const body = req.postDataJSON();
        calls.writes.push(body);
        const moved = body.move_into === target.id ? 10 : 0;
        target.total_rows += moved;
        target.succeeded_rows += moved;
        source.deleted_at = date;
        return route.fulfill({
          json: { removed: source.succeeded_rows - moved, moved, restored: 0 },
        });
      }
      if (path === `${admin}/batches/${batchId}/restore` && source.deleted_at) {
        calls.writes.push(req.postData());
        source.deleted_at = null;
        return route.fulfill({ json: { removed: 0, moved: 0, restored: 107 } });
      }
      if (path === `${admin}/x-authors/backfill`) {
        started = true;
        return route.fulfill({ status: 202, json: backfill(100) });
      }
      if (path === `${admin}/reviews/hide-by-author`) {
        const body = req.postDataJSON() as { expected_count: number };
        calls.writes.push(body);
        // Önizleme ile ilk onay arasında aynı hesaptan bir yorum daha gelir.
        if (count === 207) count++;
        if (body.expected_count !== count)
          return route.fulfill({ status: 409, json: { detail: { current_count: count } } });
        const hidden = count;
        count = 0;
        return route.fulfill({
          json: { count: hidden, linked_tickets: 1, customer_account_exists: true },
        });
      }
      if (path === `${admin}/reviews/restore-by-author` && count === 0) {
        calls.writes.push(req.postDataJSON());
        count = 208;
        return route.fulfill({ json: { count, linked_tickets: 1, customer_account_exists: true } });
      }
    }
    return route.fallback();
  };
}

function archiveApi(route: Route, path: string, url: URL, calls: Calls) {
  if (path === `${tenant}/analyze/batch`) return route.fulfill({ json: { jobs: [], total: 0 } });
  if (path === `${tenant}/categories`)
    return route.fulfill({ json: { categories: [{ code: "kargo", label_tr: "Teslimat" }] } });
  if (path === `${tenant}/taxonomies`) return route.fulfill({ json: [] });
  if (path === `${tenant}/reviews/dimension-values`) return route.fulfill({ json: { values: [] } });
  if (path === `${tenant}/reviews/${first.id}`) return route.fulfill({ json: detail });
  const id = url.searchParams.get("customer_external_id");
  const items = reviews.filter((row) => !id || row.customer_external_id === id);
  if (path === `${tenant}/reviews`) {
    calls.list.push(id);
    return route.fulfill({ json: { items, total: items.length, limit: 50, offset: 0 } });
  }
  if (path === `${tenant}/reviews/summary`) {
    calls.summary.push(id);
    return route.fulfill({ json: reviewSummary(items.length) });
  }
  return route.fallback();
}

function batchApi(route: Route, path: string) {
  const basePath = `${tenant}/analyze/batch`;
  if (path === basePath) return route.fulfill({ json: { jobs: [batch], total: 1 } });
  if (path === `${basePath}/${batchId}`) return route.fulfill({ json: batch });
  if (path === `${basePath}/${batchId}/quality-report`)
    return route.fulfill({
      json: {
        job_id: batchId,
        total_rows: 90,
        succeeded_rows: 90,
        counts: { duplicate: 0, empty: 0, informational: 0, meaningless: 0 },
        top_repeated_texts: [],
        entered_by_breakdown: [],
        summary: null,
      },
    });
  if (path === `${basePath}/${batchId}/progress`)
    return route.fulfill({
      contentType: "text/event-stream",
      body: 'event: complete\ndata: {"status":"completed","processed":90,"total":90,"succeeded":90}\n\n',
    });
  return route.fallback();
}

function formApi(route: Route, path: string, calls: Calls) {
  const method = route.request().method();
  if (method === "GET" && path === `${tenant}/analytics/journey-distribution`)
    return route.fulfill({
      json: { total: 0, stages: [], atanmamis: { total: 0, negatif: 0 } },
    });
  if (method === "GET" && path === `${tenant}/analyze/twitter-import/config`)
    return route.fulfill({
      json: {
        configured: true,
        price_per_post_usd: 0.005,
        price_per_user_usd: 0.01,
        daily_limit: 10000,
        daily_remaining: 320,
        reset_at: "2026-12-20T00:00:00Z",
      },
    });
  if (method === "POST" && path === `${tenant}/analyze/twitter-import`) {
    calls.writes.push(route.request().postDataJSON());
    return route.fulfill({ status: 409, json: { detail: { code: "fetch_active" } } });
  }
  return route.fallback();
}

type OpenX = (name: keyof typeof pages, superAdmin?: boolean) => Promise<Calls>;

const test = base.extend<{ openX: OpenX }>({
  openX: async ({ context, page, auditOrigin }, provide) => {
    const unexpected: string[] = [];
    await provide(async (name, superAdmin = false) => {
      const calls: Calls = { writes: [], list: [], summary: [] };
      const authors = adminApi(calls);
      const me: MeResponse = {
        user: {
          id: "test-1",
          full_name: "Test Kullanıcısı",
          email: "test@example.invalid",
          is_super_admin: superAdmin,
        },
        active_context: {
          tenant_id: "kurum-1",
          tenant_name: "Örnek Kurum",
          tenant_slug: "ornek",
          role: "tenant_admin",
          language: "tr",
        },
        available_tenants: [],
      };

      await context.route("**/*", async (route) => {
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
      await context.route("**/mock-api/**", async (route) => {
        const req = route.request();
        const url = new URL(req.url());
        if (url.origin !== auditOrigin) return route.fallback();
        const path = url.pathname.slice("/mock-api".length);
        if (req.method() === "GET") {
          if (path === "/auth/me") return route.fulfill({ json: me });
          if (path === `${tenant}/onboarding/category-setup`)
            return route.fulfill({
              json: { status: "skipped", can_decide: false, pending_batches: [] },
            });
          if (name === "summary") return batchApi(route, path);
          if (name === "reviews" || name === "detail") return archiveApi(route, path, url, calls);
        }
        if (name === "form") return formApi(route, path, calls);
        if (name === "authors" && superAdmin) return authors(route, path, url);
        return route.fallback();
      });
      await page.goto(`${auditOrigin}${pages[name]}`);
      return calls;
    });
    expect(unexpected, "Sahte API yanıtı tanımlanmamış istekler").toEqual([]);
  },
});

// Sabit yükseklikteki AppShell içeriği kendi içinde kaydırıyor.
async function screenshot(page: Page, name: string) {
  const main = page.getByRole("main");
  const height = await main.evaluate(async (el) => {
    await document.fonts.ready;
    // Playwright formu göndermek için sayfa kabını aşağı kaydırmış olabilir.
    for (let node: Element | null = el; node; node = node.parentElement) {
      node.scrollTo({ top: 0, behavior: "instant" });
    }
    return Math.ceil(el.getBoundingClientRect().top + el.scrollHeight) + 72;
  });
  const viewport = page.viewportSize()!;
  await page.setViewportSize({ ...viewport, height: Math.max(viewport.height, height) });
  await expect
    .poll(() =>
      main.evaluate((el) => {
        const bounds = el.getBoundingClientRect();
        return bounds.top >= 0 && bounds.top + el.scrollHeight <= window.innerHeight + 1;
      }),
    )
    .toBe(true);
  await page.screenshot({
    path: `test-results/${name}.png`,
    fullPage: true,
    animations: "disabled",
    style: "nextjs-portal { display: none !important; }",
  });
}

test.describe("X içe aktarma ve yazar işlemleri", () => {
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

  test("dönem, günlük okuma hakkı, ücret ve eşzamanlı çekim uyarısı", async ({ page, openX }) => {
    const calls = await openX("form");
    await expect(
      page.getByText("Bugün Kurum için X’ten 320 gönderi daha okunabilir."),
    ).toBeVisible();
    const period = page.locator("#twitter-period");
    await expect(period).toContainText("Son 90 gün");
    await period.click();
    await page.getByRole("option", { name: "Son 7 gün", exact: true }).click();
    await expect(period).toContainText("Son 7 gün");
    await expect(page).toHaveURL(/[?&]period_days=7(?:&|$)/);

    const count = page.locator("#twitter-count");
    await count.click();
    await page.getByRole("option", { name: "100 gönderi", exact: true }).click();
    await expect(
      page.getByText("En fazla 300 gönderi okunur. Toplam ücret en çok 4,50 USD olur."),
    ).toBeVisible();
    await expect(
      page.getByText("X, yazar bilgileri için ayrıca ücret alabilir. Bu ücret tahmine dahildir."),
    ).toBeVisible();
    await count.click();
    await page.getByRole("option", { name: "200 gönderi", exact: true }).click();
    await expect(
      page.getByText("En fazla 320 gönderi okunur. Toplam ücret en çok 4,80 USD olur."),
    ).toBeVisible();
    await page.getByLabel("Arama terimleri").fill("örnek arama");
    await page.getByRole("button", { name: "Çek ve Analiz Et", exact: true }).click();
    await expect(
      page.getByText("Bu Kurum için bir X içe aktarma işlemi zaten sırada veya devam ediyor."),
    ).toBeVisible();
    expect(calls.writes).toEqual([
      expect.objectContaining({ term: "örnek arama", period_days: 7, count: 200 }),
    ]);
    await screenshot(page, "x-import-form");
  });

  test("tamamlanan çekimde görünen eleme nedenleri ve kaydedilenler toplamı", async ({
    page,
    openX,
  }) => {
    await openX("summary");
    const summary = page.getByText(/^X'ten 240 gönderi okundu/);
    await expect(summary).toBeVisible();
    const line = await summary.innerText();
    const numbers = /X'ten (\d+) gönderi okundu · (\d+) elendi \(([^)]+)\) · (\d+) kaydedildi/.exec(
      line,
    );
    if (!numbers) throw new Error(`Çekim özeti okunamadı: ${line}`);
    const [, fetched, dropped, reasons, accepted] = numbers;
    const entries = reasons!.split(", ");
    expect(entries.sort()).toEqual(
      [
        "zaten kayıtlı 31",
        "aynı gönderi 9",
        "yeniden paylaşım 11",
        "çok kısa 8",
        "dil 7",
        "işbirliği veya reklam 4",
        "alaka dışı 65",
        "hedefi aşan 3",
        "geçersiz 2",
        "AI alaka kontrolü 10",
      ].sort(),
    );
    const total = entries.reduce((sum, item) => sum + Number(item.split(" ").at(-1)), 0);
    expect([Number(fetched), Number(dropped), Number(accepted)]).toEqual([240, 150, 90]);
    expect(total).toBe(Number(dropped));
    expect(Number(accepted) + total).toBe(Number(fetched));
    await expect(summary).toContainText("Yaklaşık 2,00 USD");
    await page.locator("summary").filter({ hasText: "X sorgusu" }).click();
    await expect(page.getByText(/Son 90 gün · x \/ all · Arama başlangıcı/)).toBeVisible();
    await expect(page.getByText(/Hedef 100 · Okuma sınırı 300 · 3 sayfa/)).toBeVisible();
    await screenshot(page, "x-import-summary");
  });

  async function expectPost(page: Page) {
    const post = page.locator("p").filter({ hasText: message });
    await expect(post).toHaveText(`${mentions.join(" ")} ${message}`);
    await expect(post.locator("span.text-muted-foreground")).toHaveText(mentions.join(" "));
    const link = page.getByRole("link", { name: `@${author}`, exact: true }).first();
    await expect(link).toBeVisible();
    await expect(link).toHaveAttribute("href", `https://x.com/${author}`);
  }

  for (const width of [1280, 375]) {
    test(`arşivde yazar bağlantısı, hitaplar ve yenilemeden sonra kullanıcı filtresi (${width})`, async ({
      page,
      openX,
    }) => {
      await page.setViewportSize({ width, height: width === 375 ? 812 : 900 });
      const calls = await openX("reviews");
      await expectPost(page);
      const cards = page.getByRole("article");
      const firstCard = cards.filter({ hasText: message });
      await expect(firstCard.getByText(unavailable, { exact: true })).toBeVisible();
      await expect(firstCard.getByText(unavailable)).toHaveClass(/text-muted-foreground/);
      const missing = cards.filter({ hasText: "@TestHesap_02" });
      await expect(missing.getByText(notFound, { exact: true })).toBeVisible();
      const unknown = cards.filter({ hasText: "Teslimat yeniden ertelendi" });
      await expect(unknown.getByRole("link", { name: "Tweeti aç" })).toBeVisible();
      await expect(unknown).not.toContainText("Bu gönderi artık");
      const other = page.getByRole("link", { name: "@TestHesap_02", exact: true });
      await expect(other).toBeVisible();
      await expect(other).toHaveAttribute("href", "https://x.com/TestHesap_02");
      const chip = page.getByRole("button", { name: "Bu kullanıcıdan 2 yorum", exact: true });
      await expect(chip).toHaveCount(2);
      await chip.first().click();
      await expect(page).toHaveURL(
        (url) => url.searchParams.get("customer_external_id") === customer,
      );
      const pill = page.getByRole("button", { name: `Kullanıcı: @${author} filtresini kaldır` });
      await expect(pill).toBeVisible();
      await expect(other).toHaveCount(0);
      await expect.poll(() => calls.summary.at(-1)).toBe(customer);
      expect(calls.list.at(-1)).toBe(customer);

      calls.list.length = 0;
      calls.summary.length = 0;
      await page.reload();
      await expect(pill).toBeVisible();
      await expectPost(page);
      await expect(firstCard.getByText(unavailable, { exact: true })).toBeVisible();
      await expect(page.getByText(notFound, { exact: true })).toHaveCount(0);
      await expect(chip).toHaveCount(2);
      await expect(other).toHaveCount(0);
      await expect.poll(() => calls.summary.at(-1)).toBe(customer);
      expect(calls.list.at(-1)).toBe(customer);
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(
        width,
      );
      expect(await page.getByRole("main").evaluate((el) => el.scrollWidth)).toBeLessThanOrEqual(
        width,
      );
      await screenshot(page, `x-reviews-${width}`);
      await pill.click();
      await expect(other).toBeVisible();
      await expect(page).toHaveURL((url) => !url.searchParams.has("customer_external_id"));
    });
  }

  test("yorum ayrıntısında kullanıcı, baştaki hitaplar ve arşiv bağlantısı", async ({
    page,
    openX,
  }) => {
    await openX("detail");
    await expectPost(page);
    const notice = page.getByText(unavailable, { exact: true });
    await expect(notice).toBeVisible();
    await expect(notice).toHaveClass(/text-muted-foreground/);
    await expect(page.getByText(notFound, { exact: true })).toHaveCount(0);
    const archive = page.getByRole("link", { name: "Bu kullanıcıdan 2 yorum" });
    await expect(archive).toBeVisible();
    const url = new URL((await archive.getAttribute("href"))!, page.url());
    expect(url.pathname).toBe("/reviews");
    expect(url.searchParams.get("customer_external_id")).toBe(customer);
    await screenshot(page, "x-review-detail");
  });

  test("süper yönetici canlı sonuçları görür, sayıyı doğrulayıp gizler ve geri getirir", async ({
    page,
    openX,
  }) => {
    const calls = await openX("authors", true);
    const backfillCard = page.getByRole("article").filter({
      has: page.getByRole("heading", { name: "X yazarlarını tamamla" }),
    });
    const preview = page.getByRole("article").filter({
      has: page.getByRole("heading", { name: "X hesabına göre gizle" }),
    });
    await expect(backfillCard.getByText("Henüz kontrol yapılmadı.")).toBeVisible();
    const start = backfillCard.getByRole("button", { name: "Kontrolü başlat" });
    await start.click();
    await expect(backfillCard.getByText("Kontrol sürüyor", { exact: false })).toBeVisible();
    await expect(start).toBeDisabled();
    const counters = backfillCard.locator("dd");
    await expect(counters).toHaveText(["100", "95", "4", "1", "3", "1"]);
    await preview.getByLabel("X kullanıcı adı").fill(`@${author}`);
    await preview.getByRole("button", { name: "Önizle" }).click();
    const status = preview.getByRole("status");
    await expect(status).toHaveText(`@${author} hesabından 207 görünür yorum`);
    await expect(preview.getByRole("listitem")).toHaveCount(200);
    await expect(preview.getByText("İlk 200 yorum gösteriliyor.")).toBeVisible();
    await expect(preview.getByText("Ticket bağlı")).toBeVisible();
    const account = preview.getByText(
      "Bu müşteri hesabı, yorumlar gizlense de Müşteri kayıp riski sayfasında görünür. Hesabı o sayfadan silebilirsiniz.",
    );
    await expect(account).toBeVisible();
    await expect(counters).toHaveText(["200", "195", "4", "1", "3", "1"], { timeout: 9000 });
    await screenshot(page, "x-admin-authors");

    const hide = preview.getByRole("button", { name: "Gizle", exact: true });
    const dialog = page.getByRole("alertdialog");
    async function confirmHide(count: number) {
      await hide.click();
      await expect(dialog).toHaveAccessibleName(
        `@${author} hesabının ${count} yorumu gizlensin mi?`,
      );
      await dialog.getByRole("button", { name: "Gizle", exact: true }).click();
      await expect(dialog).toBeHidden();
    }

    await confirmHide(207);
    await expect(
      page.getByText("Yorum sayısı değişti. Güncel sayı 208. Önizlemeyi tekrar inceleyin."),
    ).toBeVisible();
    await expect(status).toHaveText(`@${author} hesabından 208 görünür yorum`);
    await confirmHide(208);
    await expect(status).toHaveText(`@${author} hesabından 0 görünür yorum`);
    await expect(hide).toBeDisabled();
    await expect(preview.getByRole("listitem")).toHaveCount(0);
    await expect(account).toBeVisible();

    await preview.getByRole("button", { name: "Geri getir", exact: true }).click();
    await expect(dialog).toHaveAccessibleName(
      `@${author} hesabının gizlenen yorumları geri getirilsin mi?`,
    );
    await dialog.getByRole("button", { name: "Geri getir", exact: true }).click();
    await expect(dialog).toBeHidden();
    await expect(status).toHaveText(`@${author} hesabından 208 görünür yorum`);
    await expect(preview.getByRole("listitem")).toHaveCount(200);
    expect(calls.writes).toEqual([
      { handle: author, expected_count: 207 },
      { handle: author, expected_count: 208 },
      { handle: author },
    ]);
  });

  test("Yüklemeler kartında dosyayı doğrulayıp yorumları taşıma ve yüklemeyi geri getirme", async ({
    page,
    openX,
  }) => {
    const calls = await openX("authors", true);
    const card = page.getByRole("article").filter({
      has: page.getByRole("heading", { name: "Yüklemeler", exact: true }),
    });
    const source = card.getByRole("listitem").filter({ hasText: "yorumlar.csv" });
    const target = card.getByRole("listitem").filter({ hasText: "güncel.xlsx" });
    const running = card.getByRole("listitem").filter({ hasText: "yeni.csv" });
    await expect(running.getByRole("button", { name: "Kaldır" })).toBeDisabled();
    const remove = source.getByRole("button", { name: "Kaldır" });
    await remove.click();
    const dialog = page.getByRole("alertdialog");
    await expect(dialog).toHaveAccessibleName("“yorumlar.csv” (120 satır) kaldırılsın mı?");
    const into = dialog.getByLabel("Hedef yükleme");
    await expect(into).toBeHidden();
    await dialog.getByRole("button", { name: "Yorumları başka bir yüklemeye taşı" }).click();
    const confirm = dialog.getByRole("button", { name: "Kaldır", exact: true });
    await expect(confirm).toBeDisabled();
    await dialog.getByLabel("Başlangıç tarihi").fill("2026-12-01");
    await expect(confirm).toBeDisabled();
    await expect(into.getByRole("option")).toHaveCount(2);
    await into.selectOption("target");
    expect(calls.writes).toEqual([]);
    await confirm.click();
    await expect(dialog).toBeHidden();
    await expect(source.getByText("Kaldırıldı")).toBeVisible();
    await expect(target).toContainText("65 satır");
    expect(calls.writes).toEqual([{ move_from: "2026-11-30T21:00:00.000Z", move_into: "target" }]);
    await card.screenshot({ path: "test-results/batches-card.png", animations: "disabled" });
    await source.getByRole("button", { name: "Geri getir" }).click();
    await expect(remove).toBeEnabled();
    await expect(target).toContainText("65 satır");
    await remove.click();
    await expect(into).toBeHidden();
    await confirm.click();
    await expect(source.getByText("Kaldırıldı")).toBeVisible();
    expect(calls.writes.slice(1)).toEqual([null, {}]);
  });

  test("Kurum yöneticisi X yazar işlemlerine erişemez", async ({ page, openX }) => {
    await openX("authors");
    await expect(page.getByRole("heading", { name: "Yetkiniz yok" })).toBeVisible();
    await expect(page.getByRole("heading", { name: "X hesabına göre gizle" })).toHaveCount(0);
    await expect(page.getByRole("heading", { name: "X yazarlarını tamamla" })).toHaveCount(0);
    await expect(page.getByRole("heading", { name: "Yüklemeler" })).toHaveCount(0);
  });
});
