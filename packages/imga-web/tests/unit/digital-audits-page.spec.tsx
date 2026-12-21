import { auditConfig, expect, makeAudit, test } from "./digital-audits-browser";
import "./digital-audits-form.cases";
import "./digital-audits-detail.cases";
// Tek Next geliştirme sunucusu: tarayıcı senaryoları aynı işçide koşar.
import "./category-setup-flow.cases";
import "./top-questions.cases";
import "./home-page.cases";
import "./profile-draft.cases";
import "./review-pages.cases";
import "./x-pipeline.cases";
import "./category-expert.cases";
import "./assistant-panel.cases";

test.use({ channel: process.env.PLAYWRIGHT_CHROMIUM_CHANNEL, locale: "tr-TR" });

test("Kurum yöneticisi menüden veya doğrudan adresten denetimlere erişemez", async ({
  page,
  openAudits,
}) => {
  const requests: string[] = [];
  page.on("request", (req) => {
    if (req.url().includes("/mock-api/admin/digital-audits")) requests.push(req.url());
  });
  await openAudits({ isSuperAdmin: false });
  await expect(page.getByRole("heading", { name: "Yetkiniz yok" })).toBeVisible();
  await expect(page.locator('a[href="/admin/digital-audits"]')).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Denetimi başlat" })).toHaveCount(0);
  expect(requests).toEqual([]);
});

test("servis kapalıyken geçmiş denetimler erişilebilir ve form gizlidir", async ({
  page,
  openAudits,
}) => {
  await openAudits({ config: { ...auditConfig, enabled: false }, items: [makeAudit()] });
  await expect(page).toHaveTitle("Dijital Denetim");
  await expect(
    page.getByText("Denetim servisi henüz yapılandırılmadı", { exact: true }),
  ).toBeVisible();
  await expect(page.getByRole("button", { name: "Denetimi başlat" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "ornek.com" })).toBeVisible();
  const adminLinks = await page
    .locator('aside a[href^="/admin/"]')
    .evaluateAll((links) => links.map((link) => link.getAttribute("href")));
  expect(adminLinks[adminLinks.indexOf("/admin/usage") + 1]).toBe("/admin/digital-audits");
});

test("geçmiş, durumları, süreleri ve maliyetleri API sırasıyla gösterir", async ({
  page,
  openAudits,
}) => {
  await page.clock.setFixedTime(new Date("2026-01-01T10:03:05Z"));
  const base = makeAudit();
  const audits = [
    makeAudit({ id: "1", status: "queued", started_at: null, finished_at: null }),
    makeAudit({ id: "2", status: "running", finished_at: null }),
    makeAudit({ id: "3", status: "running", finished_at: null, cancel_requested: true }),
    makeAudit({
      id: "4",
      status: "succeeded",
      mode: "quick",
      quality: "high",
      usage: { ...base.usage, cost_usd: 1.23 },
    }),
    makeAudit({ id: "5", status: "failed" }),
    makeAudit({ id: "6", status: "cancelled", started_at: null }),
  ];
  await openAudits({ items: audits });
  const rows = page.getByRole("table", { name: "Denetimler" }).locator("tbody tr");
  await expect(rows.locator("td:nth-child(2)")).toHaveText([
    "Sırada",
    "Çalışıyor",
    "İptal ediliyor",
    "Tamamlandı",
    "Başarısız",
    "İptal edildi",
  ]);
  await expect(rows.nth(1).getByText("2 dk 5 sn")).toBeVisible();
  const cells = rows.nth(3).getByRole("cell");
  await expect(cells.nth(0).getByRole("button")).toHaveAttribute("title", base.target_url);
  await expect(cells.nth(2)).toHaveText("Hızlı özet");
  await expect(cells.nth(3)).toHaveText("Yüksek");
  await expect(cells.nth(4)).toHaveText("yonetim@ornek.com");
  await expect(cells.nth(5).locator("time")).toHaveAttribute("datetime", base.created_at);
  await expect(cells.nth(6)).toHaveText("20 dk 12 sn");
  await expect(cells.nth(7)).toHaveText("1,23 USD");
  await expect(rows.nth(0).getByRole("cell").nth(7)).toHaveText("-");
});

test("375 pikselde form ve ayrıntı ekrana sığar, tablo kendi içinde kaydırılır", async ({
  page,
  openAudits,
}) => {
  await page.setViewportSize({ width: 375, height: 812 });
  const audit = makeAudit({
    status: "running",
    phase: "Kaynaklar inceleniyor",
    activity: [{ at: "2026-01-01T10:01:00Z", kind: "text", text: "a".repeat(300) }],
  });
  await openAudits({ items: [audit], details: [audit] });
  await expect(page.getByRole("button", { name: "Denetimi başlat" })).toBeVisible();
  const formCard = page.locator('[data-slot="card"]').filter({ has: page.locator("form") });
  const lightBackground = await formCard.evaluate((el) => getComputedStyle(el).backgroundColor);
  await page.evaluate(() => document.documentElement.classList.add("dark"));
  await expect(formCard).not.toHaveCSS("background-color", lightBackground);
  const tableScroll = page.locator('[data-slot="table-container"]');
  await expect.poll(() => tableScroll.evaluate((el) => el.clientWidth < el.scrollWidth)).toBe(true);
  expect(await page.getByRole("main").evaluate((el) => el.scrollWidth)).toBeLessThanOrEqual(375);
  await page.getByRole("button", { name: audit.target_host }).click();
  await expect(page.getByRole("log")).toBeVisible();
  expect(await page.getByRole("dialog").evaluate((el) => el.scrollWidth)).toBeLessThanOrEqual(375);
});
