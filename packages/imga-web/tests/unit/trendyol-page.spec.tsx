import { expect, test } from "@playwright/test";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createRequire } from "node:module";
import {
  AppRouterContext,
  type AppRouterInstance,
} from "next/dist/shared/lib/app-router-context.shared-runtime";
import {
  PathnameContext,
  SearchParamsContext,
} from "next/dist/shared/lib/hooks-client-context.shared-runtime";
import { renderToStaticMarkup } from "react-dom/server";
import { Fragment, jsx, jsxs } from "react/jsx-runtime";

import TrendyolPage from "@/app/(authenticated)/analyze/trendyol/page";
import {
  trendyolKeys,
  type TrendyolConnection,
  type TrendyolJob,
  type TrendyolRun,
} from "@/hooks/use-trendyol-import";
import { ApiError } from "@/lib/api-client";
import { useAuthStore } from "@/lib/auth-store";
import type { Locale } from "@/lib/i18n/config";
import { dictionaries } from "@/lib/i18n/dictionaries";
import type { UserTenantRole } from "@/lib/types";

const path = "/analyze/trendyol";
const tenant = "tenant-a";
const jobId = "run-1";
// Playwright's TSX transform emits its browser-component descriptors. This suite
// renders the imported page in Node, so use real React elements in this worker.
const renderRuntime: { Fragment: unknown; jsx: unknown; jsxs: unknown } = createRequire(
  require.resolve("@playwright/test"),
)("playwright/jsx-runtime");
const originalRuntime = { ...renderRuntime };
test.beforeAll(() => {
  Object.assign(renderRuntime, { Fragment, jsx, jsxs });
});
test.afterAll(() => {
  Object.assign(renderRuntime, originalRuntime);
});
const router: AppRouterInstance = {
  back() {},
  forward() {},
  push() {},
  replace() {},
  refresh() {},
  prefetch() {},
};
const disconnected: TrendyolConnection = {
  connected: false,
  seller_id: null,
  display_name: null,
  sync_interval_minutes: null,
  last_sync_at: null,
  last_success_at: null,
  last_error: null,
};
const connected: TrendyolConnection = { ...disconnected, connected: true, seller_id: "347053" };
const completed: TrendyolJob = {
  status: "done",
  stage: "done",
  fetched: { questions: 12, claims: 4 },
  new_count: 13,
  skipped_existing_count: 3,
  batch_job_id: "batch-1",
  error_code: null,
  partial: false,
};

function renderPage(
  client: QueryClient,
  role: UserTenantRole,
  search = "",
  language: Locale = "tr",
) {
  // Zustand uses its initial snapshot during a server render.
  const snapshot = useAuthStore.getInitialState();
  const previous = snapshot.activeContext;
  snapshot.activeContext = {
    tenant_id: tenant,
    tenant_name: "Test Kurumu",
    tenant_slug: "test",
    language,
    role,
  };
  try {
    return renderToStaticMarkup(
      <AppRouterContext.Provider value={router}>
        <PathnameContext.Provider value={path}>
          <SearchParamsContext.Provider value={new URLSearchParams(search)}>
            <QueryClientProvider client={client}>
              <TrendyolPage />
            </QueryClientProvider>
          </SearchParamsContext.Provider>
        </PathnameContext.Provider>
      </AppRouterContext.Provider>,
    );
  } finally {
    snapshot.activeContext = previous;
    client.clear();
  }
}

function withConnection(connection: TrendyolConnection) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, retryOnMount: false } },
  });
  client.setQueryData(trendyolKeys.connection(tenant), connection);
  client.setQueryData(trendyolKeys.runs(tenant), []);
  return client;
}

test("disconnected administrator sees two empty private credential inputs", () => {
  const html = renderPage(withConnection(disconnected), "tenant_admin");
  const fields = html.match(/<input\b[^>]*type="password"[^>]*>/gi) ?? [];
  expect(fields).toHaveLength(2);
  for (const field of fields) {
    expect(field).toMatch(/autocomplete="off"/i);
    expect(field).not.toMatch(/value="[^"]+"/);
  }
  expect(html).toContain("Bağlantıyı kaydet");
});

test("connected analyst sees the seller and file instructions without management controls", () => {
  const html = renderPage(withConnection(connected), "analyst");
  expect(html).toContain("347053");
  expect(html).toMatch(/type="file"/);
  expect(html).toMatch(/Satıcı Paneli/);
  expect(html).toMatch(/CSV/);
  expect(html).toMatch(/XLSX/);
  expect(html).toContain("Ürün soruları");
  expect(html).toContain("İade talepleri");
  expect(html).toContain("Son çalıştırmalar");
  expect(html).not.toMatch(/type="password"|Bağlantıyı kaldır|Otomatik günlük çekim/);
});

test("connected administrator sees management controls without stored credential values", () => {
  const html = renderPage(withConnection(connected), "tenant_admin");
  expect(html).toContain("347053");
  expect(html).toContain("Bağlantıyı kaldır");
  expect(html).toContain("Otomatik günlük çekim");
  expect(html).not.toMatch(/type="password"/);
});

test("viewer receives the write-role notice before the import page mounts", () => {
  const html = renderPage(new QueryClient(), "viewer");
  expect(html).toContain("Yetkiniz yok");
  expect(html).not.toMatch(/Çekimi başlat|type="file"|type="password"/);
});

test("a direct link to a finished job shows an explicit path to the batch page", () => {
  const client = withConnection(connected);
  client.setQueryData(trendyolKeys.job(tenant, jobId), completed);
  const html = renderPage(client, "analyst", `job=${jobId}`);
  expect(html).toContain("Toplu yüklemeye git");
  expect(html).toMatch(/<dd[^>]*>13<\/dd>/);
});

test("past scheduled imports show their start time and status", () => {
  const client = withConnection(connected);
  const previous: TrendyolRun = {
    ...completed,
    partial: true,
    stats: { errors: { questions: "trendyol_unavailable" } },
    job_id: jobId,
    trigger: "schedule",
    started_at: "2026-12-01T09:00:00Z",
    finished_at: "2026-12-01T09:01:00Z",
  };
  client.setQueryData(trendyolKeys.runs(tenant), [previous]);
  const html = renderPage(client, "analyst");
  expect(html).toContain(previous.started_at);
  expect(html).toContain(dictionaries.tr["analyze.trendyol.trigger.schedule"]);
  expect(html).toContain(dictionaries.tr["analyze.trendyol.status.done"]);
  expect(html).toContain(dictionaries.tr["analyze.trendyol.partial.questions"]);
  expect(html).toContain(dictionaries.tr["analyze.trendyol.error.trendyol_unavailable"]);
});

for (const locale of ["tr", "en"] as const) {
  test(`failed and empty imports show their user-facing explanations in ${locale}`, () => {
    for (const code of [
      "trendyol_auth_failed",
      "trendyol_forbidden",
      "trendyol_rate_limited",
      "trendyol_unavailable",
      "trendyol_bad_file",
      "no_new_records",
      "connection_removed",
      "credential_changed",
      "sync_failed",
      "batch_missing",
      "batch_not_completed",
    ] as const) {
      const client = withConnection(connected);
      const result: TrendyolJob = {
        ...completed,
        status: code === "no_new_records" ? "empty" : "failed",
        stage: code === "no_new_records" ? "empty" : "failed",
        error_code: code,
        batch_job_id: null,
      };
      client.setQueryData(trendyolKeys.job(tenant, jobId), result);
      const html = renderPage(client, "analyst", `job=${jobId}`, locale);
      const message = dictionaries[locale][`analyze.trendyol.error.${code}`];
      expect(message).toBeTruthy();
      expect(html).toContain(renderToStaticMarkup(message));
      expect(html).not.toContain(code);
    }
  });

  test(`reports only the supplied source errors and limit in ${locale}`, () => {
    const client = withConnection(connected);
    const result: TrendyolJob = {
      ...completed,
      partial: true,
      fetched: { questions: 0, claims: 4 },
      stats: { truncated: true, errors: { claims: "trendyol_forbidden" } },
    };
    client.setQueryData(trendyolKeys.job(tenant, jobId), result);
    const html = renderPage(client, "analyst", `job=${jobId}`, locale);
    for (const key of ["partial.claims", "error.trendyol_forbidden", "truncated"]) {
      const message = dictionaries[locale][`analyze.trendyol.${key}`];
      expect(message).toBeTruthy();
      expect(html).toContain(renderToStaticMarkup(message));
    }
    expect(html).not.toContain(dictionaries[locale]["analyze.trendyol.partial.questions"]);
  });
}

test("legacy partial imports keep the generic notice without inferring a failed source", () => {
  const client = withConnection(connected);
  client.setQueryData(trendyolKeys.job(tenant, jobId), {
    ...completed,
    partial: true,
    fetched: { questions: 0, claims: 0 },
  } satisfies TrendyolJob);
  const html = renderPage(client, "analyst", `job=${jobId}`);
  expect(html).toContain(dictionaries.tr["analyze.trendyol.partial"]);
  expect(html).not.toContain(dictionaries.tr["analyze.trendyol.partial.questions"]);
  expect(html).not.toContain(dictionaries.tr["analyze.trendyol.partial.claims"]);
  expect(html).not.toContain(dictionaries.tr["analyze.trendyol.truncated"]);
});

test("both affected sources are named without exposing unknown provider error text", () => {
  const client = withConnection(connected);
  client.setQueryData(trendyolKeys.job(tenant, jobId), {
    ...completed,
    partial: true,
    stats: {
      errors: { questions: "trendyol_unavailable", claims: "private-error-detail" },
    },
  } satisfies TrendyolJob);
  const html = renderPage(client, "analyst", `job=${jobId}`);
  expect(html).toContain(dictionaries.tr["analyze.trendyol.partial.questions"]);
  expect(html).toContain(dictionaries.tr["analyze.trendyol.partial.claims"]);
  expect(html).not.toContain("private-error-detail");
});

test("a missing job offers recovery without exposing the API error body", async () => {
  const client = withConnection(connected);
  await client.prefetchQuery({
    queryKey: trendyolKeys.job(tenant, jobId),
    queryFn: () => Promise.reject(new ApiError(404, "internal-job-error")),
  });
  const html = renderPage(client, "analyst", `job=${jobId}`);
  expect(html).toContain("Bu çalıştırma bulunamadı.");
  expect(html).toContain("Yeni çekim");
  expect(html).not.toContain("internal-job-error");
});
