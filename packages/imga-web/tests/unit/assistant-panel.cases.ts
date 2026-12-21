import type { AssistantAnswer, AssistantWindow } from "@/hooks/use-assistant";
import type { MeResponse } from "@/lib/types";

import { expect, test } from "./digital-audits-browser";

const me: MeResponse = {
  user: { id: "user-1", full_name: "Deniz", email: "test@example.invalid", is_super_admin: false },
  active_context: {
    tenant_id: "kurum-1",
    tenant_name: "Örnek Kurum",
    tenant_slug: "ornek",
    role: "viewer",
    language: "tr",
  },
  available_tenants: [],
};

const question = "Son 1 ayda iadeler neden arttı?";
const current = { from: "2026-11-20", to: "2026-12-19" };
const previous = { from: "2026-10-21", to: "2026-11-19" };
const totals: AssistantWindow = {
  ...current,
  total: 120,
  negative_share: 25,
  sentiment: {},
  categories: {},
  stages: {},
  content_types: {},
  focus: null,
};
const result: AssistantAnswer = {
  answer: "İade yorumları 12’den 18’e çıktı. En sık belirtilen neden beden uyumsuzluğu.",
  highlights: ["Beden uyumsuzluğundan söz eden 9 yorum var."],
  follow_ups: ["İadelerin haftalık dağılımı nasıl?"],
  data_gaps: [],
  llm_used: true,
  model: null,
  provider: null,
  warnings: [],
  scope: {
    current,
    previous,
    period_label: "Son 30 gün",
    window_days: 30,
    focus_category: null,
    focus_category_label: null,
    focus_stage: null,
    focus_stage_label: null,
    focus_sentiment: null,
  },
  evidence: {
    current: totals,
    previous: { ...totals, ...previous, total: 100 },
    overall_delta: { total_diff: 20, total_pct_change: 20, negative_share_diff_points: 0 },
    focus_delta: null,
    category_movers: [],
    category_fallers: [],
    stage_delta: {},
    quotes: [],
    data_quality: { excludes_flagged_rows: true, stage_unassigned_current: 0 },
  },
};

test("asistan paneli sayfalar arasında sohbeti ve taslağı korur", async ({
  context,
  page,
  auditOrigin,
}) => {
  test.setTimeout(120_000);
  const calls: unknown[] = [];
  const unexpected: string[] = [];
  let sendAnswer!: () => void;
  const answerReady = new Promise<void>((resolve) => {
    sendAnswer = resolve;
  });
  await context.route(`${auditOrigin}/mock-api/**`, async (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname.slice("/mock-api".length);
    if (req.method() === "GET") {
      if (path === "/auth/me") return route.fulfill({ json: me });
      if (path === "/tenants/me/onboarding/category-setup")
        return route.fulfill({
          json: { status: "skipped", can_decide: false, pending_batches: [] },
        });
      if (path === "/tenants/me/trend-alerts") return route.fulfill({ json: [] });
      if (path === "/tenants/me/reports") return route.fulfill({ json: { reports: [] } });
      if (path === "/tenants/me/assistant/suggestions")
        return route.fulfill({ json: { items: [question] } });
    }
    if (req.method() === "POST" && path === "/tenants/me/assistant/ask") {
      calls.push(req.postDataJSON());
      await answerReady;
      return route.fulfill({ json: result });
    }
    unexpected.push(`${req.method()} ${path}`);
    return route.fulfill({ status: 501, json: {} });
  });

  const trigger = page.getByRole("button", { name: "Asistana sor", exact: true });
  const quick = page.getByRole("button", { name: "Hızlı işlemleri aç" });
  const panel = page.getByRole("dialog", { name: "Veri Asistanı" });
  const input = panel.getByRole("textbox", { name: "Sor" });
  const draft = "Peki ya geçen ay?";
  await page.setViewportSize({ width: 1280, height: 900 });
  const originPage = `${auditOrigin}/trend-alerts?status=all`;
  await page.goto(originPage);

  async function openPanel() {
    await expect(trigger).toBeInViewport();
    await expect(quick).toBeInViewport();
    const top = (await trigger.boundingBox())!;
    const bottom = (await quick.boundingBox())!;
    expect(top.y + top.height).toBeLessThanOrEqual(bottom.y);
    expect(top.x + top.width / 2).toBeGreaterThan(bottom.x);
    expect(top.x + top.width / 2).toBeLessThan(bottom.x + bottom.width);
    await quick.click();
    await expect(page.getByRole("menu")).toBeVisible();
    expect(await trigger.boundingBox()).toEqual(top);
    await trigger.click();
    await expect(input).toBeFocused();
  }

  async function capture(size: "desktop" | "mobile") {
    await expect(panel.getByText(result.answer)).toBeInViewport();
    expect(await panel.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
    await page.screenshot({
      path: `test-results/assistant-panel-${size}.png`,
      animations: "disabled",
      style: "nextjs-portal { display: none !important; }",
    });
  }

  await openPanel();
  await expect(panel.getByRole("region", { name: "Uzman" })).toHaveCount(0);
  await panel.getByRole("button", { name: question }).click();
  await expect(panel.getByText("Yanıt hazırlanıyor…")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(trigger).toBeFocused();
  await trigger.click();
  await expect(input).toBeFocused();
  await expect(input).not.toBeEditable();
  sendAnswer();
  await expect(input).toBeEditable();
  await capture("desktop");
  await panel.getByRole("button", { name: "Kanıt", exact: true }).click();
  await expect(panel.getByText("Son 30 gün", { exact: true })).toBeVisible();
  await input.fill(draft);
  await page.keyboard.press("Escape");
  await expect(panel).toHaveCount(0);
  await expect(page.getByRole("menu")).toHaveCount(0);
  await expect(trigger).toBeFocused();
  await expect(page).toHaveURL(originPage);

  await page.getByRole("link", { name: "Raporlar", exact: true }).click();
  await expect(page.getByRole("heading", { name: "Raporlar" })).toBeVisible({ timeout: 30_000 });
  await page.setViewportSize({ width: 375, height: 812 });
  await openPanel();
  await expect(panel).toHaveCSS("width", "375px");
  await expect(panel).toHaveCSS("height", "812px");
  await expect(input).toHaveValue(draft);
  await capture("mobile");
  await panel.getByRole("link", { name: "Tam sayfada aç" }).click();
  await expect(page).toHaveURL(`${auditOrigin}/assistant`, { timeout: 30_000 });
  await expect(trigger).toHaveCount(0);
  const main = page.getByRole("main");
  await expect(main.getByText(result.answer)).toBeVisible();
  await expect(main.getByRole("textbox", { name: "Sor" })).toHaveValue(draft);
  expect(calls).toEqual([{ question, history: [] }]);
  await main.getByRole("button", { name: "Sohbeti temizle" }).click();
  await expect(main.getByText(result.answer)).toHaveCount(0);
  await expect(main.getByRole("textbox", { name: "Sor" })).toHaveValue("");
  expect(unexpected).toEqual([]);
});
