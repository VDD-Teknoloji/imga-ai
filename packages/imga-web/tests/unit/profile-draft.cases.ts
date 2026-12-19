import type { MeResponse } from "@/lib/types";

import { expect, test } from "./digital-audits-browser";

const source = { title: "Örnek Katalog", url: "https://ornek.test/katalog" };
const found = { found: true, draft: "Kurum mağazalarında kumaş satar.", sources: [source] };

test.describe("İş tanımı taslağı", () => {
  test.beforeEach(async ({ context }) => {
    const me: MeResponse = {
      user: {
        id: "user-1",
        full_name: "Yönetici",
        email: "admin@ornek.test",
        is_super_admin: true,
      },
      active_context: {
        tenant_id: "kurum-1",
        tenant_name: "Örnek",
        tenant_slug: "ornek",
        role: "tenant_admin",
        language: "tr",
      },
      available_tenants: [],
    };
    await context.route("**/mock-api/**", (route) => {
      const path = new URL(route.request().url()).pathname;
      if (path === "/mock-api/auth/me") return route.fulfill({ json: me });
      if (path === "/mock-api/admin/tenants") return route.fulfill({ json: { tenants: [] } });
      return route.fulfill({ status: 404, json: {} });
    });
  });

  test("sihirbaz kaynakları gösterir ve düzenlenmiş metni onay almadan değiştirmez", async ({
    page,
    auditOrigin,
  }) => {
    const requests: unknown[] = [];
    await page.route("**/mock-api/admin/tenants/profile-draft", (route) => {
      requests.push(route.request().postDataJSON());
      return route.fulfill({ json: found });
    });
    await page.goto(`${auditOrigin}/admin/tenants`);
    await page.getByRole("button", { name: "Yeni Kurum" }).first().click();
    const dialog = page.getByRole("dialog");
    await dialog.getByLabel("İsim", { exact: true }).fill("Örnek");
    await dialog.getByRole("button", { name: "İleri" }).click();
    await dialog.getByLabel("Web sitesi").fill("ornek.test");
    const field = dialog.getByLabel("İş tanımı");
    const button = dialog.getByRole("button", { name: "Taslak oluştur", exact: true });
    await button.click();
    await expect(field).toHaveValue(found.draft);
    expect(requests).toEqual([{ name: "Örnek", website: "ornek.test" }]);
    await expect(dialog.getByText(`${found.draft.length} / 500`)).toBeVisible();
    await expect(field).toHaveAttribute("maxlength", "500");
    await expect(dialog.getByRole("link", { name: source.title })).toHaveAttribute(
      "href",
      source.url,
    );
    await page.screenshot({ path: "test-results/profile-draft-wizard.png" });

    await field.fill("Elle düzenlendi.");
    const confirmation = page.waitForEvent("dialog").then(async (prompt) => {
      await prompt.dismiss();
      return prompt.message();
    });
    await button.click();
    expect(await confirmation).toBe("Mevcut metnin yerine yazılsın mı?");
    await expect(field).toHaveValue("Elle düzenlendi.");
    const created = page.waitForRequest(
      (req) => req.url().endsWith("/mock-api/admin/tenants") && req.method() === "POST",
    );
    await page.route("**/mock-api/admin/tenants", (route) =>
      route.fulfill({ json: { tenant: { name: "Örnek" }, initial_invitation_token: null } }),
    );
    await dialog.getByRole("button", { name: "Oluştur", exact: true }).click();
    const body = (await created).postDataJSON();
    expect(body.business_description).toBe("Elle düzenlendi.");
    expect(body).not.toHaveProperty("website");
    expect(body).not.toHaveProperty("sources");
  });

  test("profilde arama sırasında yazılan metin korunur ve kaynaklar kayıtta temizlenir", async ({
    page,
    auditOrigin,
  }) => {
    const profile = { industry: null, company_size: null, business_description: null };
    let saved: unknown;
    await page.route("**/mock-api/tenants/me/profile", (route) => {
      if (route.request().method() === "PATCH") saved = route.request().postDataJSON();
      return route.fulfill({ json: saved ?? profile });
    });
    let release!: () => void;
    const pending = new Promise<void>((resolve) => (release = resolve));
    let attempts = 0;
    await page.route("**/mock-api/tenants/me/profile/draft", async (route) => {
      expect(route.request().postDataJSON()).toEqual({ website: "ornek.test" });
      await pending;
      const json = ++attempts === 1 ? { found: false, draft: "", sources: [] } : found;
      await route.fulfill({ json });
    });
    await page.goto(`${auditOrigin}/settings/profile`);
    const field = page.getByLabel("İş tanımı");
    const button = page.getByRole("button", { name: "Taslak oluştur", exact: true });
    await page.getByLabel("Web sitesi").fill("ornek.test");
    await button.click();
    await expect(page.getByRole("button", { name: "Taslak oluşturuluyor…" })).toBeDisabled();
    await field.fill("Kendi metnim.");
    release();
    await expect(
      page.getByText("Bu ad için güvenilir bilgi bulunamadı.", { exact: false }),
    ).toBeVisible();
    await expect(field).toHaveValue("Kendi metnim.");
    page.once("dialog", (prompt) => prompt.accept());
    await button.click();
    await expect(field).toHaveValue(found.draft);
    const link = page.getByRole("link", { name: source.title });
    await expect(link).toBeVisible();
    await page.screenshot({ path: "test-results/profile-draft-settings.png", fullPage: true });
    await page.getByRole("button", { name: "Kaydet", exact: true }).click();
    await expect(link).toHaveCount(0);
    expect(saved).toMatchObject({ business_description: found.draft });
    expect(saved).not.toHaveProperty("website");
    expect(saved).not.toHaveProperty("sources");
  });
});
