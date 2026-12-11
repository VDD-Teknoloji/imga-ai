import { test, expect, makeAudit } from "./digital-audits-browser";
import type { AuditArtifact, AuditDetail } from "@/hooks/use-digital-audits";

const auditPath = "**/mock-api/admin/digital-audits";
const deck: AuditArtifact = {
  name: "deck.html",
  kind: "deck",
  filename: "ornek-sunum.html",
  size: 1536,
};
const evidence: AuditArtifact = {
  name: "evidence.md",
  kind: "evidence",
  filename: "ornek-kanit.md",
  size: 768,
};
const brief: AuditArtifact = {
  name: "brief.md",
  kind: "brief",
  filename: "ornek-brif.md",
  size: 128,
};
const untrusted = '<img src=x onerror="window.invalid=true">';

test("çalışan denetimde günlük düz metin gösterir, süre işler ve iptal onay gerektirir", async ({
  page,
  openAudits,
}) => {
  let audit = makeAudit({
    status: "running",
    phase: "Rakip siteler inceleniyor",
    started_at: new Date(Date.now() - 60_000).toISOString(),
    activity: [
      { at: "2026-01-01T10:00:02Z", kind: "error", text: "Kaynak yanıt vermedi." },
      { at: "2026-01-01T10:00:00Z", kind: "text", text: untrusted },
      { at: "2026-01-01T10:00:01Z", kind: "tool", text: "https://ornek.com" },
    ],
  });
  let cancelCount = 0;
  await page.route(auditPath, (route) => route.fulfill({ json: { items: [audit] } }));
  await page.route(`${auditPath}/${audit.id}`, (route) => route.fulfill({ json: audit }));
  await page.route(`${auditPath}/${audit.id}/cancel`, (route) => {
    expect(route.request().method()).toBe("POST");
    cancelCount++;
    audit = { ...audit, cancel_requested: true };
    return route.fulfill({ status: 202, json: audit });
  });
  await openAudits({ items: [audit], details: [audit] });
  await page.getByRole("button", { name: audit.target_host, exact: true }).click();
  const detail = page.getByRole("region", { name: "Denetim ayrıntıları" });
  await expect(detail.getByText("Rakip siteler inceleniyor")).toBeVisible();
  const log = detail.getByRole("log");
  await expect(log.getByText(untrusted, { exact: true })).toBeVisible();
  await expect(log.locator("a, img, script")).toHaveCount(0);
  await expect(log.locator('[data-slot="badge"]')).toHaveText(["Not", "İşlem", "Hata"]);
  const elapsed = detail.getByText("Geçen süre").locator("+ dd");
  const initialTime = await elapsed.textContent();
  await expect(elapsed).not.toHaveText(initialTime!);
  await detail.getByRole("button", { name: "İptal et" }).click();
  const dialog = page.getByRole("alertdialog");
  await dialog.getByRole("button", { name: "Vazgeç" }).click();
  expect(cancelCount).toBe(0);
  await detail.getByRole("button", { name: "İptal et" }).click();
  await dialog.getByRole("button", { name: "İptal et" }).click();
  await expect(detail.getByRole("button", { name: "İptal et" })).toBeDisabled();
  expect(cancelCount).toBe(1);
});

test("günlük yeni kayıtları yalnızca en altta okunurken takip eder", async ({
  page,
  openAudits,
}) => {
  const activity: AuditDetail["activity"] = Array.from({ length: 35 }, (_, i) => ({
    at: new Date(i * 1000).toISOString(),
    kind: "text",
    text: `Günlük satırı ${i}`,
  }));
  const audit = makeAudit({ status: "queued", phase: null, activity });
  await page.route(`${auditPath}/${audit.id}`, (route) => route.fulfill({ json: audit }));
  await openAudits({ items: [audit], details: [audit] });
  await page.getByRole("button", { name: audit.target_host, exact: true }).click();
  const detail = page.getByRole("region", { name: "Denetim ayrıntıları" });
  await expect(detail.getByText("Hazırlanıyor")).toBeVisible();
  const log = detail.getByRole("log");
  const atBottom = () =>
    log.evaluate((el) => el.scrollTop > 0 && el.scrollHeight - el.clientHeight - el.scrollTop <= 1);
  await expect.poll(atBottom).toBe(true);
  await log.evaluate((el) => {
    el.scrollTop = 0;
    el.dispatchEvent(new Event("scroll"));
  });
  activity.push({ at: new Date().toISOString(), kind: "tool", text: "Yeni işlem" });
  await expect(log.getByText("Yeni işlem")).toBeAttached({ timeout: 10_000 });
  expect(await log.evaluate((el) => el.scrollTop)).toBe(0);
  await log.evaluate((el) => {
    el.scrollTop = el.scrollHeight;
    el.dispatchEvent(new Event("scroll"));
  });
  activity.push({ at: new Date().toISOString(), kind: "text", text: "Son not" });
  await expect(log.getByText("Son not")).toBeAttached({ timeout: 10_000 });
  await expect.poll(atBottom).toBe(true);
});

test("tamamlanan denetimin çıktıları indirilir ve silme onay gerektirir", async ({
  page,
  openAudits,
  context,
}) => {
  const audit = makeAudit({
    status: "succeeded",
    summary: `Birinci satır\n${untrusted}`,
    artifacts: [deck, evidence, brief],
    usage: {
      input_tokens: 1,
      output_tokens: 2,
      cache_read_tokens: 0,
      cache_write_tokens: 0,
      cost_usd: 1.23,
      turns: 7,
    },
  });
  let deleted = false;
  await page.route(auditPath, (route) =>
    route.fulfill({ json: { items: deleted ? [] : [audit] } }),
  );
  await page.route(`${auditPath}/${audit.id}`, (route) => {
    if (route.request().method() === "GET") return route.fulfill({ json: audit });
    expect(route.request().method()).toBe("DELETE");
    deleted = true;
    return route.fulfill({ status: 204 });
  });
  const file = "<html><title>Yalnızca indirilen sunum</title></html>";
  await page.route(`${auditPath}/${audit.id}/files/deck.html`, (route) =>
    route.fulfill({
      body: file,
      headers: { "Content-Type": "text/html", "Content-Disposition": "attachment" },
    }),
  );
  await openAudits({ items: [audit], details: [audit] });
  await page.getByRole("button", { name: audit.target_host, exact: true }).click();
  const detail = page.getByRole("region", { name: "Denetim ayrıntıları" });
  await expect(detail.getByText(audit.summary!)).toHaveCSS("white-space", "pre-wrap");
  await expect(detail.getByText("7 tur · 1,23 USD")).toBeVisible();
  await expect(detail.getByRole("button", { name: "Kanıt defterini indir (768 B)" })).toBeVisible();
  await expect(detail.getByRole("button", { name: "Görüşme brifini indir (128 B)" })).toBeVisible();
  await expect(
    detail.getByText(
      "Sunum indirilen dosyadan açılır; ok tuşlarıyla gezilir, yazdır ile PDF alınır.",
    ),
  ).toBeVisible();
  const pageUrl = page.url();
  const pagesBefore = context.pages().length;
  const downloadEvent = page.waitForEvent("download");
  await detail.getByRole("button", { name: "Sunumu indir (HTML) (1,5 KB)" }).click();
  const download = await downloadEvent;
  expect(download.suggestedFilename()).toBe(deck.filename);
  const stream = await download.createReadStream();
  const chunks: Buffer[] = [];
  for await (const chunk of stream) chunks.push(Buffer.from(chunk));
  expect(Buffer.concat(chunks).toString("utf8")).toBe(file);
  expect(context.pages()).toHaveLength(pagesBefore);
  expect(page.url()).toBe(pageUrl);
  await expect(detail.locator("iframe, img, object, embed")).toHaveCount(0);
  await detail.getByRole("button", { name: "Sil", exact: true }).click();
  const dialog = page.getByRole("alertdialog");
  await expect(dialog.getByText("Denetim ve dosyaları kalıcı olarak silinir.")).toBeVisible();
  await dialog.getByRole("button", { name: "Vazgeç" }).click();
  expect(deleted).toBe(false);
  await detail.getByRole("button", { name: "Sil", exact: true }).click();
  await dialog.getByRole("button", { name: "Sil", exact: true }).click();
  await expect(detail).toHaveCount(0);
  await expect(page.getByRole("button", { name: audit.target_host, exact: true })).toHaveCount(0);
  expect(deleted).toBe(true);
});

test("hata kodları Türkçe gösterilir ve kısmi çıktılar indirilebilir", async ({
  page,
  openAudits,
}) => {
  const failures = [
    ["timeout", "Süre sınırı aşıldı."],
    ["budget_exceeded", "Harcama üst sınırı aşıldı."],
    ["agent_failed", "Denetim tamamlanamadı."],
    ["no_output", "Denetim bitti ancak sunum üretilmedi."],
    ["runner_restarted", "Denetim servisi yeniden başlatıldı; denetim yarıda kaldı."],
    ["runner_lost", "Denetim servisi bu işi kaybetti."],
    ["runner_rejected", "Denetim servisi isteği reddetti."],
    ["skill_missing", "Denetim yönergeleri sunucuda bulunamadı."],
    ["llm_key_missing", "Yapay zekâ anahtarı tanımlı değil."],
    ["unknown", "Denetim sırasında bir hata oluştu."],
  ] as const;
  const cases = failures.map(([code, message], i) => ({
    message,
    audit: makeAudit({
      id: `audit-${i}`,
      target_host: `site-${i}.ornek.com`,
      status: "failed",
      error_code: code,
      error_message: untrusted,
      artifacts: [evidence],
    }),
  }));
  const audits = cases.map(({ audit }) => audit);
  await openAudits({ items: audits, details: audits });
  const detail = page.getByRole("region", { name: "Denetim ayrıntıları" });
  for (const [i, { audit, message }] of cases.entries()) {
    if (i > 0) await page.keyboard.press("Escape");
    await page.getByRole("button", { name: audit.target_host, exact: true }).click();
    await expect(detail.getByText(message, { exact: true })).toBeVisible();
  }
  await expect(detail.getByRole("button", { name: /Kanıt defterini indir/ })).toBeVisible();
  await expect(
    detail.getByRole("button", { name: /Sunumu indir|Görüşme brifini indir/ }),
  ).toHaveCount(0);
  await expect(detail.getByText(untrusted, { exact: true })).toBeHidden();
  await detail.getByText("Teknik ayrıntı", { exact: true }).click();
  await expect(detail.getByText(untrusted, { exact: true })).toBeVisible();
  await expect(detail.locator("img")).toHaveCount(0);
});
