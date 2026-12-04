import { expect, test, type Page } from "@playwright/test";

import type { TrendyolConnection, TrendyolJob } from "../src/hooks/use-trendyol-import";
import type { MeResponse, UserTenantRole } from "../src/lib/types";

const api = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8003";
const base = `${api}/tenants/me/analyze/trendyol-import`;
const path = "/analyze/trendyol";
const seller = "347053";
const runId = "25a9c75d-b764-4464-8a87-423b6062ffe1";
const fetching: TrendyolJob = {
  status: "fetching",
  stage: "fetching",
  fetched: { questions: 1, claims: 0 },
  new_count: 0,
  skipped_existing_count: 0,
  batch_job_id: null,
  error_code: null,
  partial: false,
};
const done: TrendyolJob = {
  ...fetching,
  status: "done",
  stage: "done",
  new_count: 1,
  batch_job_id: "batch-1",
};

async function mockApi(page: Page, role: UserTenantRole, connected = true) {
  const tenant = {
    id: "tenant-a",
    name: "Test Kurumu",
    slug: "test",
    role,
    language: "tr",
  } as const;
  const me: MeResponse = {
    user: { id: "test-user", full_name: "Test", email: "test@example.org", is_super_admin: false },
    active_context: {
      tenant_id: tenant.id,
      tenant_name: tenant.name,
      tenant_slug: tenant.slug,
      role,
      language: "tr",
    },
    available_tenants: [tenant],
  };
  let connection: TrendyolConnection = {
    connected,
    seller_id: connected ? seller : null,
    display_name: null,
    sync_interval_minutes: null,
    last_sync_at: null,
    last_success_at: null,
    last_error: null,
  };
  // The browser reaches only these fixtures. No seeded login or API service is needed.
  await page.route(`${api}/**`, (route) =>
    route.fulfill({ status: 404, json: { detail: "Unknown fixture" } }),
  );
  await page.route(`${api}/auth/me`, (route) => route.fulfill({ json: me }));
  await page.route(`${api}/tenants/me/analyze/batch?**`, (route) =>
    route.fulfill({ json: { jobs: [], total: 0 } }),
  );
  await page.route(`${base}/runs?limit=20`, (route) => route.fulfill({ json: [] }));
  await page.route(`${base}/connection`, async (route) => {
    if (route.request().method() === "PUT") {
      const input: { seller_id: string; sync_interval_minutes: number | null } = route
        .request()
        .postDataJSON();
      connection = {
        ...connection,
        connected: true,
        seller_id: input.seller_id,
        sync_interval_minutes: input.sync_interval_minutes,
      };
    }
    if (route.request().method() === "DELETE") {
      connection = {
        ...connection,
        connected: false,
        seller_id: null,
        sync_interval_minutes: null,
      };
      return route.fulfill({ status: 204 });
    }
    await route.fulfill({ json: connection });
  });
  return me;
}

test.use({ viewport: { width: 375, height: 812 } });

test("switching organizations clears the previous run, filters and credential draft", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 800 });
  const me = await mockApi(page, "tenant_admin", false);
  const second = {
    id: "tenant-b",
    name: "İkinci Kurum",
    slug: "ikinci",
    role: "tenant_admin",
    language: "tr",
  } as const;
  me.available_tenants.push(second);
  await page.route(`${api}/auth/switch-tenant`, (route) => {
    expect(route.request().postDataJSON()).toEqual({ tenant_id: second.id });
    me.active_context = {
      tenant_id: second.id,
      tenant_name: second.name,
      tenant_slug: second.slug,
      role: second.role,
      language: second.language,
    };
    return route.fulfill({ json: {} });
  });
  await page.route(`${base}/jobs/${runId}`, (route) => route.fulfill({ json: fetching }));
  await page.goto(`${path}?job=${runId}&days=180&kinds=claims&keep=1`);
  await expect(page.getByRole("progressbar")).toBeVisible();
  const secret = page.getByLabel("API Secret", { exact: true });
  await secret.fill("test-draft");
  await page.getByRole("button", { name: /Aktif kurum: Test Kurumu/ }).click();
  await page.getByRole("option", { name: /İkinci Kurum/ }).click();
  await expect(page).toHaveURL((url) => url.pathname === path && url.search === "?keep=1");
  await expect(secret).toHaveValue("");
  await expect(page.getByLabel("Dönem", { exact: true })).toHaveValue("90");
  await expect(page.getByLabel("Ürün soruları", { exact: true })).toBeChecked();
  await expect(page.getByLabel("İade talepleri", { exact: true })).toBeChecked();
  await expect(page.getByRole("progressbar")).toHaveCount(0);
});

test("admin saves, changes the daily schedule and removes a connection without retaining credentials", async ({
  page,
}) => {
  await mockApi(page, "tenant_admin", false);
  await page.goto(path);
  const key = page.getByLabel("API Key", { exact: true });
  const secret = page.getByLabel("API Secret", { exact: true });
  await page.getByLabel("Satıcı numarası", { exact: true }).fill(seller);
  const credentials = { api_key: "test-private-key", api_secret: "test-private-secret" };
  await key.fill(credentials.api_key);
  await secret.fill(credentials.api_secret);
  const put = page.waitForRequest(
    (request) => request.method() === "PUT" && request.url() === `${base}/connection`,
  );
  await page.getByRole("button", { name: "Bağlantıyı kaydet" }).press("Enter");
  expect((await put).postDataJSON()).toMatchObject({ seller_id: seller, ...credentials });
  await expect(page.getByText(new RegExp(seller))).toBeVisible();
  await expect(page.locator('input[type="password"]')).toHaveCount(0);

  const daily = page.getByRole("switch", { name: "Otomatik günlük çekim" });
  await daily.press("Space");
  await expect(key).toHaveValue("");
  await expect(secret).toHaveValue("");
  await key.fill(credentials.api_key);
  await secret.fill(credentials.api_secret);
  const schedule = page.waitForRequest(
    (request) => request.method() === "PUT" && request.url() === `${base}/connection`,
  );
  await page.getByRole("button", { name: "Değişikliği kaydet" }).click();
  expect((await schedule).postDataJSON()).toEqual({
    seller_id: seller,
    ...credentials,
    sync_interval_minutes: 1440,
  });
  await expect(key).toHaveCount(0);
  await expect(daily).toBeChecked();
  const stored = await page.evaluate(() =>
    JSON.stringify([location.href, localStorage, sessionStorage]),
  );
  for (const value of Object.values(credentials)) expect(stored).not.toContain(value);

  await page.getByRole("button", { name: "Bağlantıyı kaldır" }).click();
  await page.getByRole("button", { name: "Kaldır", exact: true }).click();
  await expect(key).toHaveValue("");
  await expect(secret).toHaveValue("");
});

test("analyst starts an import, reopens its URL and continues to the batch when it finishes", async ({
  page,
  context,
}) => {
  await mockApi(page, "analyst");
  let job = fetching;
  await page.route(base, (route) => route.fulfill({ status: 202, json: { job_id: runId } }));
  await page.route(`${base}/jobs/${runId}`, (route) => route.fulfill({ json: job }));
  await page.goto(path);
  const start = page.getByRole("button", { name: "Çekimi başlat" });
  await expect(start).toBeEnabled();
  const main = page.getByRole("main");
  expect(await main.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(
    true,
  );
  await expect(page.getByRole("switch", { name: "Otomatik günlük çekim" })).toHaveCount(0);
  const claims = page.getByLabel("İade talepleri", { exact: true });
  await claims.uncheck();
  await expect(page).toHaveURL((url) => url.searchParams.get("kinds") === "questions");
  const period = page.getByLabel("Dönem", { exact: true });
  await period.selectOption("180");
  await expect(page).toHaveURL(
    (url) =>
      url.searchParams.get("days") === "180" && url.searchParams.get("kinds") === "questions",
  );
  const formUrl = page.url();
  await page.reload();
  await expect(period).toHaveValue("180");
  await expect(claims).not.toBeChecked();
  await page.goBack();
  await expect(period).toHaveValue("90");
  await expect(claims).not.toBeChecked();
  await page.goBack();
  await expect(page).toHaveURL(/\/analyze\/trendyol$/);
  await expect(claims).toBeChecked();
  await page.goForward();
  await expect(page).toHaveURL(
    (url) => url.searchParams.get("kinds") === "questions" && !url.searchParams.has("days"),
  );
  await page.goForward();
  await expect(page).toHaveURL(formUrl);
  await expect(period).toHaveValue("180");
  await expect(claims).not.toBeChecked();
  const copied = await context.newPage();
  await mockApi(copied, "analyst");
  await copied.goto(formUrl);
  await expect(copied.getByLabel("Dönem", { exact: true })).toHaveValue("180");
  await expect(copied.getByLabel("İade talepleri", { exact: true })).not.toBeChecked();
  await page.bringToFront();
  const request = page.waitForRequest((r) => r.method() === "POST" && r.url() === base);
  await start.press("Enter");
  expect((await request).postDataJSON()).toEqual({
    kinds: ["questions"],
    lookback_days: 180,
    auto_create_tickets: false,
  });
  await expect(page).toHaveURL(new RegExp(`[?&]job=${runId}`));
  await expect(page.getByRole("progressbar")).toBeVisible();
  const url = page.url();
  const reloadJob = page.waitForRequest(`${base}/jobs/${runId}`);
  await page.reload();
  await reloadJob;
  await expect(page.getByRole("progressbar")).toBeVisible();
  await copied.route(`${base}/jobs/${runId}`, (route) => route.fulfill({ json: fetching }));
  const copiedJob = copied.waitForRequest(`${base}/jobs/${runId}`);
  await copied.goto(url);
  await copiedJob;
  await expect(copied.getByRole("progressbar")).toBeVisible();
  await copied.close();
  await page.bringToFront();
  job = {
    ...done,
    partial: true,
    stats: { errors: { questions: "trendyol_rate_limited" }, truncated: true },
  };
  await expect(page).toHaveURL(/\/analyze\/upload$/, { timeout: 25_000 });
  await expect(page.getByRole("heading", { name: "Toplu Yükleme", exact: true })).toBeVisible();
  await expect(
    page.getByText(/Ürün sorularının tamamı alınamadı.*Trendyol istek sınırına ulaşıldı/),
  ).toBeVisible();
  await page.goBack();
  await expect(page).toHaveURL(url);
  await expect(page.getByText("Toplu yüklemeye git", { exact: true })).toBeVisible();
});

test("forward navigation to a run that finished while away stays on its result", async ({
  page,
}) => {
  await mockApi(page, "analyst");
  let job = fetching;
  await page.route(base, (route) => route.fulfill({ status: 202, json: { job_id: runId } }));
  await page.route(`${base}/jobs/${runId}`, (route) => route.fulfill({ json: job }));
  await page.goto(path);
  const start = page.getByRole("button", { name: "Çekimi başlat" });
  await start.click();
  await expect(page.getByRole("progressbar")).toBeVisible();
  await expect(page).toHaveURL(new RegExp(`[?&]job=${runId}`));
  const jobUrl = page.url();
  await page.goBack();
  await expect(start).toBeEnabled();
  // React Query still has the nonterminal snapshot from the initial visit.
  job = done;
  await page.goForward();
  await expect(page.getByRole("link", { name: "Toplu yüklemeye git", exact: true })).toBeVisible();
  const unexpectedRedirect = await page.waitForURL(/\/analyze\/upload$/, { timeout: 2500 }).then(
    () => true,
    (error: unknown) => {
      if (error instanceof Error && error.name === "TimeoutError") return false;
      throw error;
    },
  );
  expect(unexpectedRedirect).toBe(false);
  await expect(page).toHaveURL(jobUrl);
});

test("upload sends the panel export as multipart and a missing job can be dismissed", async ({
  page,
}) => {
  await mockApi(page, "analyst");
  await page.route(`${base}/reviews-file`, (route) =>
    route.fulfill({ status: 202, json: { job_id: runId } }),
  );
  await page.route(`${base}/jobs/${runId}`, (route) =>
    route.fulfill({ status: 404, json: { code: "run_not_found" } }),
  );
  await page.goto(path);
  const picker = page.getByLabel("Değerlendirme dosyası", { exact: true });
  const upload = page.getByRole("button", { name: "Dosyayı yükle" });
  await expect(upload).toBeDisabled();
  await picker.setInputFiles({
    name: "export.pdf",
    mimeType: "application/pdf",
    buffer: Buffer.from("export"),
  });
  await expect(picker).toHaveAttribute("aria-invalid", "true");
  await expect(upload).toBeDisabled();
  const csv = "Yorum,Yıldız\nÇok iyi,5";
  await picker.setInputFiles({
    name: "degerlendirme.csv",
    mimeType: "text/csv",
    buffer: Buffer.from(csv),
  });
  const request = page.waitForRequest(`${base}/reviews-file`);
  await upload.click();
  const sent = await request;
  const data = new Response(new Uint8Array(sent.postDataBuffer() ?? []), {
    headers: { "content-type": sent.headers()["content-type"] ?? "" },
  });
  const file = (await data.formData()).get("file");
  expect(file).toBeInstanceOf(File);
  if (!(file instanceof File)) throw new Error("Expected a multipart file");
  expect(file.name).toBe("degerlendirme.csv");
  expect(await file.text()).toBe(csv);
  await expect(page.getByText("Bu çalıştırma bulunamadı.", { exact: true })).toBeVisible();
  await expect(page).toHaveURL(new RegExp(`[?&]job=${runId}`));
  await page.getByRole("button", { name: "Yeni çekim", exact: true }).click();
  await expect(page).toHaveURL(/\/analyze\/trendyol$/);
  await expect(picker).toBeVisible();
});
