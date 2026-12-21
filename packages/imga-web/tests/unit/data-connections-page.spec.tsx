import { expect, test } from "@playwright/test";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  AppRouterContext,
  type AppRouterInstance,
} from "next/dist/shared/lib/app-router-context.shared-runtime";
import {
  PathParamsContext,
  PathnameContext,
  SearchParamsContext,
} from "next/dist/shared/lib/hooks-client-context.shared-runtime";
import { createRequire } from "node:module";
import { renderToStaticMarkup } from "react-dom/server";
import { Fragment, jsx, jsxs } from "react/jsx-runtime";

import DataConnectionsPage from "@/app/(authenticated)/admin/tenants/[id]/data-connections/page";
import {
  adminBatchesKey,
  batchMove,
  canRemoveBatch,
  type AdminBatch,
} from "@/hooks/use-admin-batches";
import {
  dataConnectionKeys,
  type DataConnection,
  type DataConnectionRun,
} from "@/hooks/use-data-connections";
import { useAuthStore } from "@/lib/auth-store";
import { xAuthorKey, xBackfillKey, type XBackfillRun } from "@/hooks/use-x-authors";
import type { Locale } from "@/lib/i18n/config";
import { dictionaries } from "@/lib/i18n/dictionaries";

// Render the real page in this Node worker using React's JSX runtime.
const runtime: { Fragment: unknown; jsx: unknown; jsxs: unknown } = createRequire(
  require.resolve("@playwright/test"),
)("playwright/jsx-runtime");
const originalRuntime = { ...runtime };
test.beforeAll(() => {
  Object.assign(runtime, { Fragment, jsx, jsxs });
});
test.afterAll(() => {
  Object.assign(runtime, originalRuntime);
});

const tenantId = "route-id";
const batch: AdminBatch = {
  id: "batch-a",
  file_name: "reviews.csv",
  total_rows: 42,
  succeeded_rows: 41,
  created_at: "2026-12-01T10:00:00Z",
  status: "completed",
  deleted_at: null,
};
const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
test.afterEach(() => client.clear());

const run: DataConnectionRun = {
  job_id: "job-a",
  status: "done",
  new_count: 17,
  skipped_existing_count: 9,
  started_at: "2026-01-01T10:00:00Z",
  finished_at: "2026-01-01T10:02:00Z",
};
const connection: DataConnection = {
  id: "connection-a",
  kind: "asakai",
  external_account_id: "987654",
  streams: ["review", "ticket"],
  status: "active",
  sync_interval_minutes: 360,
  last_sync_at: run.started_at,
  last_success_at: run.finished_at,
  last_error: null,
  last_run: run,
};

const router: AppRouterInstance = {
  back() {},
  forward() {},
  push() {},
  replace() {},
  refresh() {},
  prefetch() {},
};

function renderPage(isSuperAdmin: boolean, locale: Locale = "tr", search = "") {
  const snapshot = useAuthStore.getInitialState();
  const { user, activeContext } = snapshot;
  snapshot.user = { id: "user-1", full_name: "", email: "", is_super_admin: isSuperAdmin };
  snapshot.activeContext = {
    tenant_id: "other-id",
    tenant_name: null,
    tenant_slug: null,
    language: locale,
    role: "tenant_admin",
  };
  try {
    return renderToStaticMarkup(
      <PathParamsContext.Provider value={{ id: tenantId }}>
        <QueryClientProvider client={client}>
          <AppRouterContext.Provider value={router}>
            <PathnameContext.Provider value={`/admin/tenants/${tenantId}/data-connections`}>
              <SearchParamsContext.Provider value={new URLSearchParams(search)}>
                <DataConnectionsPage />
              </SearchParamsContext.Provider>
            </PathnameContext.Provider>
          </AppRouterContext.Provider>
        </QueryClientProvider>
      </PathParamsContext.Provider>,
    );
  } finally {
    snapshot.user = user;
    snapshot.activeContext = activeContext;
  }
}

test("direct page access as a Kurum administrator stops before connections mount", () => {
  const html = renderPage(false);
  expect(html).toContain(dictionaries.tr["admin.tenants.forbidden.title"]);
  expect(html).not.toContain("<form");
  expect(html).not.toContain(dictionaries.tr["admin.x.backfill.title"]);
  expect(html).not.toContain(dictionaries.tr["admin.x.visibility.title"]);
  expect(html).not.toContain(dictionaries.tr["admin.batches.title"]);
  expect(client.getQueryCache().getAll()).toHaveLength(0);
});

test("only terminal uploads still in history can be removed or receive reviews", () => {
  for (const status of ["completed", "failed", "cancelled"] as const) {
    expect(canRemoveBatch({ ...batch, status })).toBe(true);
    expect(canRemoveBatch({ ...batch, status, deleted_at: batch.created_at })).toBe(false);
  }
  for (const status of ["queued", "processing"] as const) {
    expect(canRemoveBatch({ ...batch, status })).toBe(false);
  }
});

test("moves need a valid local start day and an available destination", () => {
  for (const date of ["", "invalid"]) expect(batchMove(date, batch.id, [batch])).toBeNull();
  expect(batchMove("2026-12-01", "", [batch])).toBeNull();
  expect(batchMove("2026-12-01", batch.id, [])).toBeNull();
  expect(batchMove("2026-12-01", batch.id, [batch])).toEqual({
    move_from: new Date(2026, 11, 1).toISOString(),
    move_into: batch.id,
  });
});

test("a super administrator sees the route Kurum, creation form, schedules and run counts", () => {
  client.setQueryData(dataConnectionKeys.list(tenantId), { items: [connection] });
  client.setQueryData(dataConnectionKeys.runs(tenantId, connection.id), { items: [run] });
  client.setQueryData(dataConnectionKeys.list("other-id"), {
    items: [{ ...connection, external_account_id: "22222222" }],
  });
  const html = renderPage(true);
  expect(html).toContain(connection.external_account_id);
  expect(html).not.toContain("22222222");
  expect(html).toContain("MessAI");
  expect(html).toContain("AsakAI");
  expect(html).toContain("<form");
  expect(html).toContain('type="checkbox"');
  expect(html).toContain("Şimdi çek");
  expect(html).toContain("Duraklat");
  expect(html).toContain("Son çalıştırmalar");
  for (const value of [
    "conversation_day",
    "social_comment",
    "contacts",
    "review",
    "ticket",
  ] as const) {
    expect(html).toContain(dictionaries.tr[`admin.connections.stream.${value}`]);
  }
  expect(html).toContain("<table");
  for (const count of [run.new_count, run.skipped_existing_count]) {
    expect(html).toMatch(new RegExp(`<td[^>]*>${count}</td>`));
  }
  expect(html).toContain("Günlük");
  expect(html).toContain("6 saatte bir");
  expect(html).toContain("Kapalı");
});

test("a paused connection offers resume and disables manual sync", () => {
  client.setQueryData(dataConnectionKeys.list(tenantId), {
    items: [{ ...connection, status: "paused" }],
  });
  const html = renderPage(true);
  expect(html).toContain(dictionaries.tr["admin.connections.state.paused"]);
  expect(html).toContain(dictionaries.tr["admin.connections.resume"]);
  const buttons = html.match(/<button\b[^>]*>[\s\S]*?<\/button>/g) ?? [];
  const sync = buttons.find((button) => button.includes("Şimdi çek"));
  expect(sync).toBeDefined();
  expect(sync).toMatch(/^<button\b[^>]*\bdisabled/);
});

for (const locale of ["tr", "en"] as const) {
  test(`uploads use the route Kurum and show removed items in ${locale}`, () => {
    client.setQueryData(adminBatchesKey(tenantId), [
      batch,
      { ...batch, id: "batch-b", deleted_at: batch.created_at },
    ]);
    client.setQueryData(adminBatchesKey("other-id"), [{ ...batch, file_name: "other.csv" }]);
    const html = renderPage(true, locale);
    expect(html).toContain(batch.file_name);
    expect(html).not.toContain("other.csv");
    for (const key of ["title", "remove", "restore", "deleted"]) {
      expect(html).toContain(dictionaries[locale][`admin.batches.${key}`]);
    }
  });

  test(`X preview uses the handle in the URL and the route Kurum in ${locale}`, () => {
    const row = {
      id: "post-1",
      date: run.started_at,
      text: "visible review",
      has_ticket: true,
      source_url: "https://x.com/Test/status/123",
    };
    client.setQueryData(xAuthorKey(tenantId, "test"), {
      count: 203,
      customer_account_exists: true,
      items: Array.from({ length: 200 }, (_, i) => ({ ...row, id: `post-${i}` })),
    });
    client.setQueryData(xAuthorKey("other-id", "test"), {
      count: 1,
      items: [{ ...row, text: "other review" }],
    });
    const html = renderPage(true, locale, "handle=%40Test");
    const messages = dictionaries[locale];
    for (const key of ["title", "hide", "restore", "ticket", "preview", "customerAccount"]) {
      expect(html).toContain(messages[`admin.x.visibility.${key}`]);
    }
    expect(html).toContain(messages["admin.x.visibility.previewLimit"]!.replace("{shown}", "200"));
    expect(html).toContain(
      messages["admin.x.visibility.count"]!.replace("{handle}", "Test").replace("{count}", "203"),
    );
    expect(html).toContain('value="Test"');
    expect(html).toContain(row.text);
    expect(html).toContain(row.source_url);
    expect(html).not.toContain("other review");
    expect(renderPage(true, locale)).not.toContain(row.text);
    expect(messages["admin.x.visibility.confirmHide"]).toContain("{count}");
    client.setQueryData(xAuthorKey(tenantId, "test"), {
      count: 1,
      customer_account_exists: false,
      items: [row],
    });
    const single = renderPage(true, locale, "handle=%40Test");
    expect(single).not.toContain(messages["admin.x.visibility.customerAccount"]);
    expect(single).not.toContain(
      messages["admin.x.visibility.previewLimit"]!.replace("{shown}", "1"),
    );
  });

  test(`shows the selected Kurum's X backfill counters and disables repeat starts in ${locale}`, () => {
    const active: XBackfillRun = {
      job_id: "backfill-id",
      status: "running",
      updated_at: run.started_at!,
      checked: 91,
      resolved: 63,
      unresolved: 17,
      not_found: 10,
      unavailable: 7,
      failed: 11,
    };
    client.setQueryData(xBackfillKey(tenantId), active);
    client.setQueryData(xBackfillKey("other-id"), { ...active, checked: 999 });
    const html = renderPage(true, locale);
    const messages = dictionaries[locale];
    expect(html).toContain(messages["admin.x.backfill.title"]);
    expect(html).toContain(messages["admin.x.backfill.state.running"]);
    expect(html).not.toContain(">999</dd>");
    const counters = [
      "checked",
      "resolved",
      "unresolved",
      "failed",
      "not_found",
      "unavailable",
    ] as const;
    for (const field of counters) {
      expect(html).toContain(messages[`admin.x.backfill.${field}`]);
      expect(html).toContain(`>${active[field]}</dd>`);
    }
    const buttons = html.match(/<button\b[^>]*>[\s\S]*?<\/button>/g) ?? [];
    const start = buttons.find((b) => b.includes(messages["admin.x.backfill.start"]!));
    expect(start).toMatch(/^<button\b[^>]*\bdisabled/);

    client.setQueryData(xBackfillKey(tenantId), {
      ...active,
      status: "completed",
      not_found: 0,
      unavailable: 0,
    });
    const historical = renderPage(true, locale);
    expect(historical).toContain(">17</dd>");
    expect(historical).not.toContain(messages["admin.x.backfill.not_found"]);
    expect(historical).not.toContain(messages["admin.x.backfill.unavailable"]);
  });

  test(`renders every connection error in ${locale} and suppresses unknown provider text`, () => {
    const codes = [
      "source_not_configured",
      "source_unavailable",
      "source_tenant_not_found",
      "no_new_records",
      "sync_busy",
    ] as const;
    const unknown = "unrecognized_provider_detail";
    client.setQueryData(dataConnectionKeys.list(tenantId), {
      items: [...codes, unknown].map((code, index) => ({
        ...connection,
        id: String(index),
        status: "error",
        last_error: code,
      })),
    });
    const html = renderPage(true, locale);
    for (const code of codes) {
      const translated = dictionaries[locale][`admin.connections.error.${code}`];
      expect(translated).toBeTruthy();
      expect(html).toContain(renderToStaticMarkup(translated));
      expect(html).not.toContain(code);
    }
    expect(html).not.toContain(unknown);
  });
}
