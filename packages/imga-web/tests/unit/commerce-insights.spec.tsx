import { expect, test } from "@playwright/test";
import { QueryClient, QueryClientProvider, QueryObserver } from "@tanstack/react-query";
import {
  AppRouterContext,
  type AppRouterInstance,
} from "next/dist/shared/lib/app-router-context.shared-runtime";
import {
  PathnameContext,
  SearchParamsContext,
} from "next/dist/shared/lib/hooks-client-context.shared-runtime";
import { createRequire } from "node:module";
import { renderToStaticMarkup } from "react-dom/server";
import { Fragment, jsx, jsxs } from "react/jsx-runtime";

import CommercePage from "@/app/(authenticated)/insights/commerce/page";
import {
  commerceQueryKey,
  type CommerceDays,
  type CommerceInsights,
  type CommerceLens,
  type CommerceReport,
  useCommerceInsights,
  useGenerateCommerceInsights,
} from "@/hooks/use-commerce-insights";
import { useAuthStore } from "@/lib/auth-store";
import type { Locale } from "@/lib/i18n/config";
import { dictionaries } from "@/lib/i18n/dictionaries";
import type { UserTenantRole } from "@/lib/types";

const pagePath = "/insights/commerce";
const apiPath = "/tenants/me/insights/commerce";
const router: AppRouterInstance = {
  back() {},
  forward() {},
  push() {},
  replace() {},
  refresh() {},
  prefetch() {},
};
// Use real React elements when rendering a TSX page in a Playwright Node worker.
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

const client = new QueryClient({
  defaultOptions: { queries: { retry: false, retryOnMount: false } },
});
const realFetch = globalThis.fetch;
const initial = useAuthStore.getInitialState();
const originalAuth = { user: initial.user, activeContext: initial.activeContext };
const period = { start: "2026-08-01", end: "2026-10-30" };
const report = {
  id: "report-1",
  generated_at: "2026-10-31T11:00:00Z",
  period,
  review_count: 375,
  sample_count: 160,
  model_label: "test-model",
  summary: "Paket hasarı kayıtlarda öne çıkıyor.",
  findings: [
    {
      title: "Paket hasarı",
      description: "Koruyucu karton eksik.",
      products: ["Kupa & Set"],
      suggested_action: "Pakete destek ekleyin.",
      effect: "returns",
      priority: "high",
      evidence: [
        {
          review_id: "review-1",
          quote: "iletişim: contact@example.invalid",
          channel: "Atölye",
          date: "2026-10-23",
        },
      ],
    },
  ],
} satisfies CommerceReport;
const candidates: CommerceInsights = {
  lens: "returns",
  days: 90,
  period,
  report: null,
  stats: {
    total: 375,
    previous_total: 341,
    negative: 25,
    with_product: 31,
    by_kind: [{ kind: "review", count: 375 }],
    by_category: [{ code: "quality", count: 375, negative: 25 }],
    by_channel: [{ channel: "Atölye", count: 375 }],
    by_product: [{ product: "Kupa & Set", count: 31, negative: 8 }],
  },
};
const reported: CommerceInsights = { ...candidates, report };
const empty: CommerceInsights = {
  ...candidates,
  stats: {
    total: 0,
    previous_total: 7,
    negative: 0,
    with_product: 0,
    by_kind: [],
    by_category: [],
    by_channel: [],
    by_product: [],
  },
};

function login(
  role: UserTenantRole = "analyst",
  language: Locale = "tr",
  superAdmin = false,
  tenant = "a",
) {
  const auth = {
    activeContext: { tenant_id: tenant, tenant_name: tenant, tenant_slug: tenant, role, language },
    user: { id: "user-1", full_name: "", email: "", is_super_admin: superAdmin },
  };
  Object.assign(initial, auth);
  useAuthStore.setState(auth);
}
test.beforeEach(() => login());
test.afterEach(() => {
  globalThis.fetch = realFetch;
  Object.assign(initial, originalAuth);
  useAuthStore.setState(originalAuth);
  client.clear();
});

function renderPage(search = "") {
  return renderToStaticMarkup(
    <AppRouterContext.Provider value={router}>
      <PathnameContext.Provider value={pagePath}>
        <SearchParamsContext.Provider value={new URLSearchParams(search)}>
          <QueryClientProvider client={client}>
            <CommercePage />
          </QueryClientProvider>
        </SearchParamsContext.Provider>
      </PathnameContext.Provider>
    </AppRouterContext.Provider>,
  );
}

function hooks(lens: CommerceLens = "returns", days: CommerceDays = 90) {
  function useSubject() {
    return {
      read: useCommerceInsights(lens, days),
      generate: useGenerateCommerceInsights(lens, days),
    };
  }
  let result!: ReturnType<typeof useSubject>;
  function Probe() {
    result = useSubject();
    return null;
  }
  renderToStaticMarkup(
    <QueryClientProvider client={client}>
      <Probe />
    </QueryClientProvider>,
  );
  return result;
}

async function load(data: CommerceInsights) {
  globalThis.fetch = async (input, init) => {
    const url = new URL(input instanceof Request ? input.url : input);
    expect(url.pathname).toBe(apiPath);
    expect(url.searchParams.get("lens")).toBe(data.lens);
    expect(url.searchParams.get("days")).toBe(String(data.days));
    expect(init?.method).toBe("GET");
    return Response.json(data);
  };
  await hooks(data.lens, data.days).read.refetch({ throwOnError: true });
}

function message(key: string, locale: Locale = "tr") {
  const value = dictionaries[locale][`insights.commerce.${key}`];
  if (!value) throw new Error(`Missing ${locale} translation for ${key}`);
  return renderToStaticMarkup(value);
}
function buttonWith(html: string, label: string) {
  return (html.match(/<button\b[^>]*>[\s\S]*?<\/button>/g) ?? []).some((button) =>
    button.includes(label),
  );
}

test("distinguishes an empty candidate set from a period awaiting its first report", async () => {
  await load(empty);
  expect(renderPage()).toContain(message("noCandidates"));
  await load(candidates);
  const html = renderPage();
  expect(html).toContain(message("noReport"));
  expect(html).not.toContain(message("noCandidates"));
  expect(buttonWith(html, message("generate"))).toBe(true);
  expect(html).toContain("341");
  expect(html).toMatch(/25\s*\/\s*375/);
  expect(html).toMatch(/31\s*\/\s*375/);
});

test("renders findings, masked evidence and a review link for each product and quote", async () => {
  await load(reported);
  const html = renderPage();
  const finding = report.findings[0];
  if (!finding) throw new Error("Fixture requires a finding");
  for (const text of [
    report.summary,
    finding.title,
    finding.description,
    finding.suggested_action,
    "Kupa &amp; Set",
  ]) {
    expect(html).toContain(text);
  }
  expect(html).toContain("[e-posta]");
  expect(html).not.toContain("contact@example.invalid");
  expect(html).toContain('href="/reviews/review-1"');
  expect(html).toContain("160");
  const href = html.match(/href="(\/reviews\?[^"]+)"/)?.[1];
  expect(href).toBeDefined();
  const url = new URL(String(href).replaceAll("&amp;", "&"), "https://example.invalid");
  expect(url.searchParams.get("product_lines")).toBe("Kupa & Set");
  expect(buttonWith(html, message("refresh"))).toBe(true);
});

test("hides the product table when no candidate has a product name", async () => {
  await load({ ...candidates, stats: { ...candidates.stats, with_product: 0, by_product: [] } });
  const html = renderPage();
  expect(html).not.toContain(message("products"));
  expect(html).not.toContain("product_lines=");
  expect(html).toContain("<table");
});

test("viewers can read reports but only writers see the generation controls", async () => {
  for (const [data, key] of [
    [candidates, "generate"],
    [reported, "refresh"],
  ] as const) {
    await load(data);
    for (const [role, superAdmin, visible] of [
      ["viewer", false, false],
      ["tenant_admin", false, true],
      ["analyst", false, true],
      ["viewer", true, true],
    ] as const) {
      login(role, "tr", superAdmin);
      const html = renderPage();
      expect(buttonWith(html, message(key))).toBe(visible);
      if (data.report) expect(html).toContain(report.summary);
    }
  }
});

test("selects the active Kurum, lens and period from a shared URL", async () => {
  await load(reported);
  await load({ ...empty, lens: "sales", days: 90 });
  await load({ ...candidates, lens: "sales", days: 180 });
  login("analyst", "tr", false, "b");
  await load({ ...empty, lens: "sales", days: 180 });
  expect(renderPage("lens=sales&days=180")).toContain(message("noCandidates"));
  login();
  expect(renderPage("lens=sales&days=180")).toContain(message("noReport"));
  expect(renderPage("lens=sales&days=90")).toContain(message("noCandidates"));
  expect(renderPage()).toContain(report.summary);
});

test("a downgrade to viewer blocks both stale and new generation calls before HTTP", async () => {
  const previous = hooks().generate;
  login("viewer");
  const current = hooks().generate;
  let requests = 0;
  globalThis.fetch = async () => {
    requests += 1;
    return Response.json(reported, { status: 201 });
  };
  for (const generation of [previous, current]) {
    await expect(generation.mutateAsync()).rejects.toMatchObject({ status: 403 });
  }
  expect(requests).toBe(0);
});

test("posts the selected filters and refreshes just the matching active query", async () => {
  await load(candidates);
  await load({ ...empty, lens: "sales" });
  const key = commerceQueryKey("a", "returns", 90);
  const reloaded = { ...reported, stats: { ...reported.stats, total: 376 } };
  const cached = client.getQueryCache().find<CommerceInsights>({ queryKey: key });
  if (!cached) throw new Error("Expected an existing commerce query");
  const observer = new QueryObserver<CommerceInsights>(client, {
    ...cached.options,
    queryKey: key,
    staleTime: Infinity,
  });
  const unsubscribe = observer.subscribe(() => {});
  const started = Promise.withResolvers<void>();
  const reply = Promise.withResolvers<Response>();
  const requests: RequestInit[] = [];
  globalThis.fetch = async (input, init) => {
    const url = new URL(input instanceof Request ? input.url : input);
    expect(url.pathname).toBe(apiPath);
    requests.push(init ?? {});
    if (init?.method === "GET") {
      expect(url.searchParams.get("lens")).toBe("returns");
      expect(url.searchParams.get("days")).toBe("90");
      return Response.json(reloaded);
    }
    started.resolve();
    return reply.promise;
  };
  const completion = hooks().generate.mutateAsync();
  try {
    await started.promise;
    const html = renderPage();
    const disabled = html.match(/<button\b[^>]*\bdisabled[^>]*>[\s\S]*?<\/button>/g) ?? [];
    expect(disabled.some((button) => button.includes(message("generate")))).toBe(true);
    expect(html).toContain(message("generating"));
  } finally {
    reply.resolve(Response.json(reported, { status: 201 }));
    try {
      await completion;
    } finally {
      unsubscribe();
    }
  }
  expect(requests.map((init) => init.method)).toEqual(["POST", "GET"]);
  expect(JSON.parse(String(requests[0]?.body))).toEqual({ lens: "returns", days: 90 });
  expect(client.getQueryData(key)).toEqual(reloaded);
  expect(client.getQueryState(commerceQueryKey("a", "sales", 90))?.isInvalidated).toBe(false);
});

for (const locale of ["tr", "en"] as const) {
  test(`shows a localized explanation for all four API error codes in ${locale}`, async () => {
    login("analyst", locale);
    for (const [code, status] of [
      ["insufficient_data", 400],
      ["llm_key_missing", 412],
      ["insight_invalid", 502],
      ["llm_unavailable", 503],
    ] as const) {
      globalThis.fetch = async () => Response.json({ detail: { code } }, { status });
      const response = await hooks().read.refetch();
      expect(response.error).toMatchObject({ status, body: { detail: { code } } });
      const html = renderPage();
      expect(html).toContain(message(`errors.${code}`, locale));
      expect(html).not.toContain(code);
    }
  });
}
