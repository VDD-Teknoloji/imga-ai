import type { ReviewSummaryResponse } from "@/hooks/use-review-summary";
import { dictionaries } from "@/lib/i18n/dictionaries";
import type { MeResponse, ReviewListItem, UserTenantRole } from "@/lib/types";

import { expect, test as base } from "./digital-audits-browser";

const categories = [
  { code: "kargo", label_tr: "Kargo" },
  { code: "iade", label_tr: "İade" },
  { code: "diger", label_tr: "Diğer" },
].map((c) => ({ ...c, id: c.code, is_global: true, is_enabled: true, is_archived: false }));

const summary: ReviewSummaryResponse = {
  total: 10,
  sentiment: { NÖTR: 10 },
  avg_sentiment_score: 0,
  nps: { promoter: 0, passive: 0, detractor: 0, with_nps: 0, score: null },
  sources: [],
  categories: [],
  entered_by: [],
  daily: [],
  ticket_linked: 0,
  viral_negative_count: 0,
  quality: { clean: 10, duplicate: 0, empty: 0, informational: 0, meaningless: 0 },
  question_count: 10,
  content_types: { question: 10 },
  top_questions: [
    {
      category_code: "kargo",
      category_label: "Kargo",
      count: 7,
      questions: [
        { text: "Kargom nerede?", count: 4, subcategory_label: "Gönderi takibi" },
        {
          text: "Teslimat günü değiştirilebilir mi?",
          count: 2,
          subcategory_label: "Teslimat tarihi",
        },
        { text: "Hangi kargo firmasıyla çalışıyorsunuz?", count: 1, subcategory_label: null },
      ],
    },
    {
      category_code: "iade",
      category_label: "İade",
      count: 3,
      questions: [
        { text: "İade nasıl yapılır?", count: 2, subcategory_label: "İade koşulları" },
        { text: "Ücret ne zaman geri ödenir?", count: 1, subcategory_label: null },
      ],
    },
  ],
};

const test = base.extend<{
  openArchive: (
    role?: UserTenantRole,
    superAdmin?: boolean,
    report?: { employee?: number },
  ) => Promise<URLSearchParams[]>;
}>({
  openArchive: async ({ context, page, auditOrigin }, provide) => {
    const unexpected: string[] = [];
    await provide(async (role = "tenant_admin", is_super_admin = false, report) => {
      const calls: URLSearchParams[] = [];
      let markedCustomer = false;
      const me: MeResponse = {
        user: { id: "user", email: "test@example.invalid", full_name: "Test", is_super_admin },
        active_context: {
          tenant_id: "kurum",
          tenant_slug: "ornek",
          tenant_name: "Örnek Kurum",
          role,
          language: "tr",
        },
        available_tenants: [],
      };
      await context.route("**/mock-api/**", async (route) => {
        const request = route.request();
        const url = new URL(request.url());
        const path = url.pathname.slice("/mock-api".length);
        if (
          request.method() === "POST" &&
          path === "/tenants/me/reviews/kargo0/mark-customer" &&
          !markedCustomer
        ) {
          markedCustomer = true;
          return route.fulfill({ json: { review_id: "kargo0", quality_flag: null } });
        }
        if (request.method() === "GET") {
          if (path === "/auth/me") return route.fulfill({ json: me });
          if (path === "/tenants/me/onboarding/category-setup")
            return route.fulfill({
              json: { status: "applied", can_decide: false, pending_batches: [] },
            });
          if (path === "/tenants/me/analyze/batch") {
            const jobs = report
              ? [
                  {
                    job_id: "batch-1",
                    file_name: "reviews.csv",
                    created_at: "2026-12-15T08:30:00Z",
                    status: "completed",
                    total_rows: 10,
                    succeeded_rows: 10,
                    failed_rows: 0,
                    tickets_created: 0,
                  },
                ]
              : [];
            return route.fulfill({ json: { jobs, total: jobs.length } });
          }
          if (report && path === "/tenants/me/analyze/batch/batch-1/quality-report")
            return route.fulfill({
              json: {
                job_id: "batch-1",
                total_rows: 10,
                succeeded_rows: 10,
                counts: {
                  duplicate: 0,
                  empty: 0,
                  informational: 0,
                  meaningless: 0,
                  off_topic: 2,
                  ...report,
                },
                top_repeated_texts: [],
                entered_by_breakdown: [],
                summary: null,
              },
            });
          if (path === "/tenants/me/categories") return route.fulfill({ json: { categories } });
          if (path === "/tenants/me/taxonomies") return route.fulfill({ json: [] });
          if (path === "/tenants/me/reviews/dimension-values")
            return route.fulfill({ json: { values: [] } });
          const offTopic = url.searchParams.get("quality_flags") === "off_topic";
          if (path === "/tenants/me/reviews/summary") {
            if (!offTopic) return route.fulfill({ json: summary });
            return route.fulfill({
              json: {
                ...summary,
                total: 1,
                sentiment: { NÖTR: 1 },
                quality: { ...summary.quality, clean: 0, off_topic: 1 },
                question_count: 0,
                content_types: {},
                top_questions: [],
              },
            });
          }
          if (path === "/tenants/me/reviews") {
            calls.push(url.searchParams);
            const employees = url.searchParams
              .get("quality_flags")
              ?.split(",")
              .includes("employee");
            const items: ReviewListItem[] = summary.top_questions
              .filter(
                (g) =>
                  !url.searchParams.has("primary_categories") ||
                  url.searchParams.get("primary_categories")?.split(",").includes(g.category_code),
              )
              .flatMap((g) =>
                g.questions
                  .flatMap((q) => Array.from({ length: q.count }, () => q))
                  .map((q, i) => ({
                    id: g.category_code + i,
                    is_employee: !!employees && g.category_code === "kargo" && i === 0,
                    text: q.text,
                    author_handle: null,
                    customer_external_id: null,
                    leading_mentions: [],
                    x_post_state: null,
                    same_customer_count: 1,
                    sentiment_label: "NÖTR",
                    sentiment_score: 0,
                    primary_category: g.category_code,
                    primary_confidence: 0.9,
                    decision: "skipped_mode" as const,
                    decision_reason: null,
                    ticket_id: null,
                    batch_job_id: null,
                    source_type: "manual" as const,
                    analyzed_at: "2026-12-15T08:30:00Z",
                    review_date: "2026-12-15T08:30:00Z",
                    submitted_by_user_id: null,
                    override_count: 0,
                    company_perspective_code: null,
                    company_perspective_label_tr: q.subcategory_label,
                    content_type: "question" as const,
                  })),
              );
            if (offTopic) {
              const item: ReviewListItem = {
                ...items[0]!,
                text: "Bu yorum başka bir mağaza hakkında.",
                primary_category: "diger",
                company_perspective_code: "baska_marka_konu_disi",
                company_perspective_label_tr: "Başka marka ya da konu dışı",
                content_type: null,
                quality_flag: "off_topic",
              };
              return route.fulfill({ json: { items: [item], total: 1, limit: 50, offset: 0 } });
            }
            const rows = employees ? items.filter((r) => r.is_employee && !markedCustomer) : items;
            return route.fulfill({
              json: { items: rows, total: rows.length, limit: 50, offset: 0 },
            });
          }
        }
        unexpected.push(`${request.method()} ${path}${url.search}`);
        return route.fulfill({ status: 501, json: {} });
      });
      await page.goto(auditOrigin + (report ? "/analyze/upload/history" : "/reviews"));
      return calls;
    });
    expect(unexpected, "Beklenmeyen API istekleri").toEqual([]);
  },
});

test("konu dışı etiketi arşiv ve raporda iki dilde tanımlıdır", () => {
  for (const key of ["reviews.qualityFilter.offTopic", "analyze.history.qualityReport.offTopic"]) {
    expect(dictionaries.tr[key]).toBe("Konu dışı");
    expect(dictionaries.en[key]).toBe("Off topic");
  }
});

test.describe("Arşivde sorular ve veri kalitesi", () => {
  test.beforeAll(async ({ auditOrigin }, info) => {
    info.setTimeout(180_000);
    const response = await fetch(`${auditOrigin}/reviews`);
    expect(response.ok).toBe(true);
    const history = await fetch(`${auditOrigin}/analyze/upload/history`);
    expect(history.ok).toBe(true);
  });
  test("soru grupları arşivi kategori ve içerik türüne göre filtreler", async ({
    page,
    openArchive,
  }) => {
    await page.setViewportSize({ width: 1280, height: 1320 });
    const calls = await openArchive();
    const block = page.getByRole("region", { name: "En çok sorulanlar" });
    await expect(block.getByText("Gönderi takibi")).toBeVisible();
    await expect(block.getByText("İade koşulları")).toBeVisible();
    await expect(block.getByText("4×")).toBeVisible();
    await expect(
      block.getByRole("button", { name: "İade kategorisindeki 3 soruyu göster" }),
    ).toBeVisible();
    await page.screenshot({
      path: "test-results/top-questions.png",
      animations: "disabled",
      fullPage: true,
    });
    await block.getByRole("button", { name: "Kargo kategorisindeki 7 soruyu göster" }).click();
    const remove = page.getByRole("button", { name: "Kargo filtresini kaldır" });
    await expect(remove).toBeVisible();
    await expect(page).toHaveURL(/primary_categories=kargo&content_types=question/);
    await expect.poll(() => calls.at(-1)?.get("primary_categories")).toBe("kargo");
    expect(calls.at(-1)?.get("content_types")).toBe("question");
    const deepLink = page.url();
    await page.reload();
    await expect(remove).toBeVisible();
    await remove.click();
    await expect(page).toHaveURL(/reviews\?content_types=question$/);
    await page.goBack();
    await expect(remove).toBeVisible();
    await page.goto(deepLink);
    await expect(remove).toBeVisible();
    await page.getByRole("button", { name: "Ana kategori (1)" }).click();
    await page.getByRole("menuitemcheckbox", { name: "Diğer" }).click();
    await expect(page.getByRole("button", { name: "Diğer filtresini kaldır" })).toBeVisible();
    await expect(page).toHaveURL(/primary_categories=kargo%2Cdiger/);
  });

  test("konu dışı filtresi, satır etiketi ve özeti URL ile geri yüklenir", async ({
    page,
    openArchive,
  }) => {
    const calls = await openArchive("viewer");
    await page.getByRole("button", { name: "Veri kalitesi: Tümü" }).click();
    await page.getByRole("menuitemradio", { name: "Konu dışı" }).click();
    await expect.poll(() => calls.at(-1)?.get("quality_flags")).toBe("off_topic");
    await expect(page).toHaveURL(/reviews\?quality_flags=off_topic$/);
    const rowLabel = page.getByRole("article").getByText("Konu dışı", { exact: true });
    await expect(rowLabel).toBeVisible();
    await expect(page.getByText("Konu dışı: 1", { exact: true })).toBeVisible();
    const link = page.url();
    await page.reload();
    await expect(rowLabel).toBeVisible();
    await page.getByRole("button", { name: "Veri kalitesi: Konu dışı filtresini kaldır" }).click();
    await expect(page).toHaveURL(/\/reviews$/);
    await expect(rowLabel).toHaveCount(0);
    await page.goBack();
    await expect(rowLabel).toBeVisible();
    const tab = await page.context().newPage();
    await tab.goto(link);
    await expect(tab.getByRole("article").getByText("Konu dışı", { exact: true })).toBeVisible();
    await tab.close();
  });

  for (const [role, superAdmin] of [
    ["tenant_admin", false],
    ["viewer", true],
    ["viewer", false],
    ["analyst", false],
  ] as const) {
    test(`çalışan filtresi rolü ${role}, super admin ${superAdmin}`, async ({
      page,
      openArchive,
    }) => {
      const calls = await openArchive(role, superAdmin);
      const action = page.getByRole("button", { name: "Müşteri yorumu olarak işaretle" });
      await page.getByRole("button", { name: "Veri kalitesi: Tümü" }).click();
      await expect(page.getByRole("menuitemradio", { name: "Konu dışı" })).toBeVisible();
      await expect(action).toHaveCount(0);
      const employee = page.getByRole("menuitemradio", { name: "Çalışan geri bildirimi" });
      if (superAdmin || role === "tenant_admin") {
        await employee.click();
        await expect.poll(() => calls.at(-1)?.get("quality_flags")).toBe("employee");
        await expect(page.getByRole("region", { name: "En çok sorulanlar" })).toHaveCount(0);
        await action.click();
        const confirm = page.getByRole("alertdialog");
        await expect(confirm.getByText(/sonraki analizlerde müşteri yorumu/)).toBeVisible();
        await confirm.getByRole("button", { name: "İptal" }).click();
        await expect(confirm).toHaveCount(0);
        await action.click();
        await confirm.getByRole("button", { name: "Müşteri yorumu olarak işaretle" }).click();
        await expect(page.getByText("Bu filtrelerle eşleşen analiz yok")).toBeVisible();
        await expect(action).toHaveCount(0);
        await expect(page).toHaveURL(/quality_flags=employee/);
      } else {
        await expect(page.getByRole("menuitemradio", { name: "Anlamsız" })).toBeVisible();
        await expect(employee).toHaveCount(0);
        await page.goto(new URL("/reviews?quality_flags=employee", page.url()).href);
        await expect(page.getByRole("heading", { name: "Yetkiniz yok" })).toBeVisible();
        await expect(page.getByText("Çalışan geri bildirimi")).toHaveCount(0);
        await expect(action).toHaveCount(0);
      }
    });
  }

  for (const [role, superAdmin, report, expected] of [
    ["tenant_admin", false, { employee: 3 }, 3],
    ["viewer", true, { employee: 0 }, 0],
    ["analyst", false, { employee: 0 }, null],
    ["tenant_admin", false, {}, null],
  ] as const) {
    test(`kalite raporu çalışan sayısı, ${role}, super admin ${superAdmin}, sonuç ${expected}`, async ({
      page,
      openArchive,
    }) => {
      await openArchive(role, superAdmin, report);
      await page.getByRole("button", { name: "Kalite Raporu" }).click();
      const dialog = page.getByRole("dialog", { name: "Veri Kalitesi Raporu" });
      await expect(dialog.getByText("Anlamsız")).toBeVisible();
      await expect(dialog.getByText("Konu dışı").locator("+ dd")).toHaveText("2");
      const employee = dialog.getByText("Çalışan geri bildirimi");
      if (expected === null) await expect(employee).toHaveCount(0);
      else await expect(employee.locator("+ dd")).toHaveText(String(expected));
    });
  }
});
