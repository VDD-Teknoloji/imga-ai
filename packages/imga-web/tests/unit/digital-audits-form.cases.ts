import { auditConfig, expect, makeAudit, test } from "./digital-audits-browser";

const endpoint = "**/mock-api/admin/digital-audits";

test("validates the site and competitor count before submitting, and limits the optional note", async ({
  page,
  openAudits,
}) => {
  let posts = 0;
  await page.route(endpoint, async (route) => {
    if (route.request().method() === "POST") posts++;
    await route.fallback();
  });
  await openAudits({ config: { ...auditConfig, max_competitors: 1 } });
  const start = page.getByRole("button", { name: "Denetimi başlat" });
  const site = page.getByLabel("Site adresi");
  const competitors = page.getByLabel("Rakip siteler");
  const notes = page.getByLabel("Ek not");

  await start.click();
  await expect(site).toHaveAccessibleDescription("Site adresini girin.");
  await site.fill("https://ornek.com:geçersiz");
  await start.click();
  await expect(site).toHaveAccessibleDescription("Geçerli, herkese açık bir site adresi girin.");
  await site.fill("ornek.com");
  await competitors.fill("ornek.com/bir\nornek.com/iki");
  await start.click();
  await expect(competitors).toHaveAccessibleDescription(/En fazla 1 rakip site girebilirsiniz\./);

  await notes.fill("a".repeat(2001));
  await expect(notes).toHaveValue("a".repeat(2000));
  await expect(page.getByText("2000 / 2000", { exact: true })).toBeVisible();
  expect(posts).toBe(0);
});

test("displays each creation error in its field or at the submit button", async ({
  page,
  openAudits,
}) => {
  const errors = [
    {
      code: "invalid_url",
      status: 422,
      field: "Site adresi",
      message: "Geçerli, herkese açık bir site adresi girin.",
    },
    {
      code: "invalid_competitors",
      status: 422,
      field: "Rakip siteler",
      message: "Rakip site adreslerini kontrol edin.",
    },
    {
      code: "invalid_notes",
      status: 422,
      field: "Ek not",
      message: "Ek notu kontrol edin. En fazla 2000 karakter girebilirsiniz.",
    },
    {
      code: "queue_full",
      status: 409,
      message: "Sırada çok fazla denetim var. Biri bitince yeniden deneyin.",
    },
    {
      code: "audit_runner_unconfigured",
      status: 503,
      message: "Denetim servisi henüz yapılandırılmadı.",
    },
    { code: "unknown", status: 500, message: "Denetim başlatılamadı. Yeniden deneyin." },
  ];
  let response: (typeof errors)[number];
  await page.route(endpoint, async (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    return route.fulfill({ status: response.status, json: { code: response.code } });
  });
  await openAudits();
  await page.getByLabel("Site adresi").fill("https://ornek.com");
  for (response of errors) {
    await page.getByRole("button", { name: "Denetimi başlat" }).click();
    await expect(page.getByRole("alert").filter({ hasText: response.message })).toBeVisible();
    if (response.field) {
      const field = page.getByLabel(response.field);
      await expect(field).toHaveAttribute("aria-invalid", "true");
      await expect(field).toHaveAccessibleDescription(new RegExp(response.message));
    }
  }
});

test("submits the configured audit, selects its detail and resets the form", async ({
  page,
  openAudits,
}) => {
  const detail = makeAudit({
    id: "yeni-denetim",
    target_url: "https://ornek.com/magaza",
    status: "queued",
    phase: "Denetim sırası bekleniyor",
    mode: "quick",
    quality: "high",
    finished_at: null,
    started_at: null,
  });
  let body: unknown;
  let created = false;
  let finishRequest = () => {};
  const pending = new Promise<void>((resolve) => {
    finishRequest = resolve;
  });
  await page.route(endpoint, async (route) => {
    if (route.request().method() === "POST") {
      body = route.request().postDataJSON();
      await pending;
      created = true;
      return route.fulfill({ status: 201, json: detail });
    }
    return route.fulfill({ json: { items: created ? [detail] : [] } });
  });
  await openAudits({ details: [detail] });
  const site = page.getByLabel("Site adresi");
  const competitors = page.getByLabel("Rakip siteler");
  const notes = page.getByLabel("Ek not");
  const start = page.getByRole("button", { name: "Denetimi başlat" });
  await site.fill("  ornek.com/magaza  ");
  await competitors.fill(" ornek.com/bir \n\n ornek.com/iki ");
  await notes.fill("Hedef kitle");
  await page.getByText("Hızlı özet", { exact: true }).click();
  await page.getByText("Yüksek", { exact: true }).click();
  try {
    await start.click();
    await expect(start).toBeDisabled();
    await expect
      .poll(() => body)
      .toEqual({
        url: detail.target_url,
        competitors: ["ornek.com/bir", "ornek.com/iki"],
        notes: "Hedef kitle",
        mode: "quick",
        quality: "high",
        language: "tr",
      });
  } finally {
    finishRequest();
  }
  await expect(page.getByRole("dialog").getByText("Denetim sırası bekleniyor")).toBeVisible();
  await expect(page.getByText("Denetim sıraya alındı.", { exact: true })).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(site).toHaveValue("");
  await expect(competitors).toHaveValue("");
  await expect(notes).toHaveValue("");
  await expect(page.getByRole("radio", { name: "Tam denetim" })).toBeChecked();
  await expect(page.getByRole("radio", { name: /Standart/ })).toBeChecked();
  await expect(page.getByTitle(detail.target_url).first()).toBeVisible();
});
