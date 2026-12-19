import type { Page } from "@playwright/test";

import type { AssistantAnswer } from "@/hooks/use-assistant";
import type { CategoryExplanation, ExpertEvidence } from "@/hooks/use-category-expert";
import { assistant } from "@/lib/i18n/dictionaries/assistant";
import type { MeResponse, ReviewDetail } from "@/lib/types";

import { expect, test as base } from "./digital-audits-browser";

const review: ReviewDetail = {
  id: "8a0ad281-1111-4222-8333-444444444444",
  text: "Ürün sağlam geldi ama kargom çok gecikti. Teslimat üç gün sürdü.",
  text_hash: "hash-1",
  author_handle: null,
  customer_external_id: null,
  same_customer_count: 0,
  leading_mentions: [],
  x_post_state: null,
  review_date: "2026-12-12T12:00:00Z",
  analyzed_at: "2026-12-12T12:01:00Z",
  source_type: "manual",
  batch_job_id: null,
  sentiment: { label: "NEGATIF", score: -0.7, raw_score: -0.7, final_score: -0.7 },
  categorization: { primary: "urun", primary_confidence: 0.62 },
  company_perspective: { code: null, label_tr: null },
  overrides_applied: [],
  ticket_id: null,
  auto_ticket_decision: "skipped_mode",
  auto_ticket_decision_reason: null,
  nps_score: null,
  nps_category: null,
};

const explanation: CategoryExplanation = {
  verdict: "better_fit",
  explanation:
    "Müşteri ürünün sağlam geldiğini belirtiyor. Şikâyet teslimatın gecikmesiyle ilgili.",
  quotes: ["Ürün sağlam geldi", "kargom çok gecikti"],
  alternative: {
    code: "kargo",
    label: "Teslimat",
    reason: "Gecikme, ürünün durumundan daha belirgin.",
  },
  suggested_category: "kargo",
  suggested_label: "Teslimat",
  model: "test-model",
  created_at: "2026-12-19T10:00:00Z",
  cached: false,
};

function response(answer: string, evidence: ExpertEvidence): AssistantAnswer {
  return {
    answer,
    evidence,
    highlights: [],
    follow_ups: [],
    data_gaps: [],
    llm_used: false,
    model: null,
    provider: null,
    warnings: [],
    scope: {
      period_label: "Son 30 gün",
      current: { from: "2026-11-20", to: "2026-12-19" },
      previous: { from: "2026-10-21", to: "2026-11-19" },
      window_days: 30,
      focus_category: null,
      focus_category_label: null,
      focus_stage: null,
      focus_stage_label: null,
      focus_sentiment: null,
    },
  };
}

const sentiment = response("En çok olumsuz yorum Teslimat, Ödeme ve Ürün kategorilerinde.", {
  kind: "category_sentiment",
  rows: [
    { code: "kargo", label: "Teslimat", positive: 10, neutral: 4, negative: 6, negative_share: 30 },
    { code: "odeme", label: "Ödeme", positive: 3, neutral: 2, negative: 5, negative_share: 50 },
    { code: "urun", label: "Ürün", positive: 5, neutral: 2, negative: 1, negative_share: 12.5 },
    {
      code: "destek",
      label: "Müşteri desteği",
      positive: 7,
      neutral: 1,
      negative: 0,
      negative_share: 0,
    },
  ],
});
const churn = response("Ayrılma niyeti belirten 3 yorumda müşteri numarası yok.", {
  kind: "category_churn",
  rows: [
    { code: "kargo", label: "Teslimat", customers: 4, unattributed: 2 },
    { code: "odeme", label: "Ödeme", customers: 2, unattributed: 1 },
  ],
  unattributed_total: 3,
});
const reference = response(explanation.explanation, {
  kind: "category_explanation",
  review_id: review.id,
  explanation: { ...explanation, cached: true },
});

const test = base.extend<{
  openExpert: (name: "review" | "assistant", superAdmin?: boolean) => Promise<unknown[]>;
}>({
  openExpert: async ({ context, page, auditOrigin }, provide) => {
    const unmocked: string[] = [];
    await provide(async (name, superAdmin = true) => {
      const calls: unknown[] = [];
      const me: MeResponse = {
        user: {
          id: "user-1",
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
        const req = route.request();
        const url = new URL(req.url());
        if (
          url.origin === auditOrigin &&
          !url.pathname.startsWith("/mock-api/") &&
          (url.pathname.startsWith("/_next/") ||
            url.pathname.startsWith("/__nextjs") ||
            req.headers().rsc === "1" ||
            !["fetch", "xhr"].includes(req.resourceType()))
        )
          return route.continue();
        unmocked.push(`${req.method()} ${url.pathname}${url.search}`);
        return route.fulfill({ status: 501, json: {} });
      });
      await context.route(`${auditOrigin}/mock-api/**`, async (route) => {
        const req = route.request();
        const path = new URL(req.url()).pathname.slice("/mock-api".length);
        const detail = `/tenants/me/reviews/${review.id}`;
        if (req.method() === "GET") {
          if (path === "/auth/me") return route.fulfill({ json: me });
          if (path === "/tenants/me/onboarding/category-setup")
            return route.fulfill({
              json: { status: "skipped", can_decide: false, pending_batches: [] },
            });
          if (name === "review") {
            if (path === detail) return route.fulfill({ json: review });
            if (path === "/tenants/me/taxonomies") return route.fulfill({ json: [] });
            if (path === "/tenants/me/categories")
              return route.fulfill({
                json: {
                  categories: [
                    { code: "kargo", label_tr: "Teslimat" },
                    { code: "urun", label_tr: "Ürün" },
                  ],
                },
              });
          }
          if (name === "assistant" && path === "/tenants/me/assistant/suggestions")
            return route.fulfill({ json: { items: ["Son 1 ayda iadeler neden arttı?"] } });
        }
        if (req.method() === "POST" && superAdmin) {
          if (name === "review" && path === `${detail}/category-explanation`) {
            calls.push(req.postDataJSON());
            if (calls.length === 1) return route.fulfill({ json: explanation });
            if (calls.length === 2)
              return route.fulfill({
                json: {
                  ...explanation,
                  verdict: "weak",
                  suggested_category: null,
                  suggested_label: null,
                },
              });
            return route.fulfill({ status: 504, json: { detail: { code: "timeout" } } });
          }
          if (name === "assistant" && path === "/tenants/me/assistant/ask") {
            const { question } = req.postDataJSON() as { question: string };
            calls.push(question);
            if (question === assistant.tr["expert.askSentiment"])
              return route.fulfill({ json: sentiment });
            if (question === assistant.tr["expert.askChurn"]) return route.fulfill({ json: churn });
            if (question === assistant.tr["expert.askReference"])
              return route.fulfill({ json: reference });
          }
        }
        return route.fallback();
      });
      await page.goto(auditOrigin + (name === "review" ? `/reviews/${review.id}` : "/assistant"));
      return calls;
    });
    expect(unmocked, "Sahte API yanıtı tanımlanmamış istekler").toEqual([]);
  },
});

async function capture(page: Page, name: string) {
  const main = page.getByRole("main");
  const { width, height } = page.viewportSize()!;
  const needed = await main.evaluate(async (el) => {
    await document.fonts.ready;
    // The assistant scrolls the shell to the latest reply, so measure from the top.
    el.scrollIntoView({ block: "start", behavior: "instant" });
    return Math.ceil(el.getBoundingClientRect().top + el.scrollHeight) + 72;
  });
  await page.setViewportSize({ width, height: Math.max(height, needed) });
  await expect
    .poll(() =>
      main.evaluate((el) => {
        const { top, bottom } = el.getBoundingClientRect();
        return top >= 0 && bottom <= window.innerHeight + 1;
      }),
    )
    .toBe(true);
  expect(await main.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(
    width,
  );
  await page.screenshot({
    path: `test-results/expert-${name}.png`,
    fullPage: true,
    animations: "disabled",
    style: "nextjs-portal { display: none !important; }",
  });
}

test.describe("Kategori uzmanı", () => {
  test.describe.configure({ timeout: 120_000 });
  test.use({
    viewport: { width: 1280, height: 900 },
    timezoneId: "Europe/Istanbul",
    contextOptions: { reducedMotion: "reduce" },
  });

  test("süper yönetici gerekçeyi, öneriyi, yenilemeyi ve hatayı görür", async ({
    page,
    openExpert,
  }) => {
    const calls = await openExpert("review");
    await page.getByRole("button", { name: "Bu kategori neden?" }).click();
    await expect(page.getByText("Daha uygun kategori var")).toBeVisible();
    await expect(page.getByText(explanation.explanation)).toBeVisible();
    await expect(page.getByText("“kargom çok gecikti”")).toBeVisible();
    await expect(
      page.getByText("Gecikme, ürünün durumundan daha belirgin.", { exact: false }),
    ).toBeVisible();
    await expect(page.locator(`time[datetime="${explanation.created_at}"]`)).toBeVisible();
    const suggestion = page.getByText("Önerilen kategori").locator("..");
    await expect(suggestion.getByText("Teslimat")).toBeVisible();
    await expect(suggestion.getByRole("button", { name: "Kararı Düzelt" })).toBeVisible();
    await capture(page, "review-detail");

    const refresh = page.getByRole("button", { name: "Yeniden değerlendir" });
    await refresh.click();
    await expect(page.getByText("Zayıf", { exact: true })).toBeVisible();
    await expect(suggestion).toHaveCount(0);
    await refresh.click();
    await expect(page.getByRole("main").getByRole("alert")).toHaveText(
      "Açıklama zamanında alınamadı. Tekrar deneyin.",
    );
    expect(calls).toEqual([{ force: false }, { force: true }, { force: true }]);
  });

  test("Kurum yöneticisi kategori açıklaması isteyemez", async ({ page, openExpert }) => {
    await openExpert("review", false);
    await expect(page.getByText("Analiz #8a0ad281", { exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "Bu kategori neden?" })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Kararı Düzelt" })).toHaveCount(1);
  });

  test("Kurum yöneticisine yalnız olağan sorular önerilir", async ({ page, openExpert }) => {
    await openExpert("assistant", false);
    await expect(
      page.getByRole("button", { name: "Son 1 ayda iadeler neden arttı?" }),
    ).toBeVisible();
    await expect(page.getByRole("region", { name: "Uzman" })).toHaveCount(0);
    await expect(page.getByRole("button", { name: /kategori bazında/ })).toHaveCount(0);
  });

  for (const width of [1280, 375]) {
    test(`uzman duygu ve ayrılma tablolarını ve yorum kanıtını gösterir (${width} px)`, async ({
      page,
      openExpert,
    }) => {
      await page.setViewportSize({ width, height: 900 });
      const calls = await openExpert("assistant");
      const group = page.getByRole("region", { name: "Uzman" });
      await expect(group.getByRole("button")).toHaveCount(3);
      await group.getByRole("button", { name: /kategori bazında/ }).click();
      const sentiments = page.getByRole("table", { name: /Kategoriye göre duygu dağılımı/ });
      await expect(sentiments.locator("tbody tr")).toHaveCount(4);
      await expect(sentiments.locator("tbody th")).toHaveText([
        "Teslimat",
        "Ödeme",
        "Ürün",
        "Müşteri desteği",
      ]);
      await expect(sentiments.locator("tbody tr").nth(2).locator("td").last()).toContainText(
        "%12,5",
      );

      await group.getByRole("button", { name: /ayrılmakla/ }).click();
      const threats = page.getByRole("table", { name: /Kategoriye göre ayrılma niyeti/ });
      await expect(threats.locator("tbody tr").first().locator("td")).toContainText(["4", "2"]);
      await expect(page.getByText(churn.answer)).toBeVisible();

      await group.getByRole("button", { name: /Bu yorum neden/ }).click();
      const question = page.getByRole("textbox", { name: "Sor" });
      await expect(question).toHaveValue("#8a0ad281 Bu yorum neden bu kategoride?");
      await expect(question).toBeFocused();
      expect(calls).toHaveLength(2);
      await question.press("Enter");
      await expect(page.getByText(explanation.explanation)).toHaveCount(1);
      await expect(page.getByText("“kargom çok gecikti”")).toBeVisible();
      await expect(page.getByRole("link", { name: "Yorumu aç #8a0ad281" })).toHaveAttribute(
        "href",
        `/reviews/${review.id}`,
      );
      await expect(page.getByRole("button", { name: "Kanıt", exact: true })).toHaveCount(0);
      expect(calls).toHaveLength(3);
      await capture(page, `assistant-${width}`);
    });
  }
});
