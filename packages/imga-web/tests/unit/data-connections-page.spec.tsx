import { expect, test } from "@playwright/test";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { PathParamsContext } from "next/dist/shared/lib/hooks-client-context.shared-runtime";
import { createRequire } from "node:module";
import { renderToStaticMarkup } from "react-dom/server";
import { Fragment, jsx, jsxs } from "react/jsx-runtime";

import DataConnectionsPage from "@/app/(authenticated)/admin/tenants/[id]/data-connections/page";
import {
  dataConnectionKeys,
  type DataConnection,
  type DataConnectionRun,
} from "@/hooks/use-data-connections";
import { useAuthStore } from "@/lib/auth-store";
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

function renderPage(isSuperAdmin: boolean, locale: Locale = "tr") {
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
          <DataConnectionsPage />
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
  expect(client.getQueryCache().getAll()).toHaveLength(0);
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
