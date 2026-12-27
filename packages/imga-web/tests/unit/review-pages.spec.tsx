import { expect, test } from "@playwright/test";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  CustomerSuggestions,
  candidateWindow,
  customerArchiveUrl,
  unlinkedArchiveUrl,
} from "@/app/(authenticated)/churn/customer-suggestions";
import { buildReviewFilterParams } from "@/hooks/use-reviews";
import type { CustomerCandidates } from "@/lib/intelligence-types";
import { createRequire } from "node:module";
import { renderToStaticMarkup } from "react-dom/server";
import { Fragment, jsx, jsxs } from "react/jsx-runtime";
import { BriefingHero } from "@/app/(authenticated)/executive-briefing/_components/briefing-hero";
import { useAuthStore } from "@/lib/auth-store";
import type { BriefingKpiChange, ExecutiveBriefing, UserTenantRole } from "@/lib/types";
import type { Locale } from "@/lib/i18n/config";

const runtime: { Fragment: unknown; jsx: unknown; jsxs: unknown } = createRequire(
  require.resolve("@playwright/test"),
)("playwright/jsx-runtime");
const originalRuntime = { ...runtime };
const initial = useAuthStore.getInitialState();
const originalContext = initial.activeContext;
test.beforeAll(() => {
  Object.assign(runtime, { Fragment, jsx, jsxs });
});
test.afterAll(() => {
  Object.assign(runtime, originalRuntime);
});

function login(language: Locale = "tr", role: UserTenantRole = "analyst") {
  initial.activeContext = {
    tenant_id: "acme",
    tenant_name: "Acme",
    tenant_slug: "acme",
    role,
    language,
  };
  useAuthStore.setState({ activeContext: initial.activeContext });
}
test.beforeEach(() => login());
test.afterEach(() => {
  initial.activeContext = originalContext;
  useAuthStore.setState({ activeContext: originalContext });
});

function kpi(metric: string, current: number, previous: number): BriefingKpiChange {
  return { metric, current, previous, direction: "flat", change_pct: null };
}

function hero(...kpi_changes: BriefingKpiChange[]) {
  const briefing: ExecutiveBriefing = {
    id: "1",
    period: "quarter",
    date_from: "2026-09-20",
    date_to: "2026-12-19",
    batch_id: null,
    headline: "x".repeat(150),
    kpi_changes,
    critical_insights: [],
    top_actions: [],
    model_name: "test",
    token_usage: null,
    generated_at: "2026-12-19",
  };
  return renderToStaticMarkup(<BriefingHero briefing={briefing} />).replaceAll("&#x27;", "'");
}

const negative = kpi("Negatif Yorum Oranı", 0.25, 0.2);
test("briefing explains stored data, sentiment scale and point change", () => {
  const html = hero(kpi("Toplam Yorum", 24, 31), kpi("Ortalama Duygu", -0.21, 0), negative);
  expect(html).toContain(
    "Bu özet, 20 Eyl 2026 – 19 Ara 2026 arasında sisteme alınmış 24 yorumun analizine dayanıyor.",
  );
  expect(html).toContain("önceki dönem 31");
  expect(html).toContain("−0,21 · hafif olumsuz");
  expect(html).toContain("−1 çok olumsuz, +1 çok olumlu");
  expect(html).toContain("%25 (24 yorumun 6'sı)");
  expect(html).toContain("önceki döneme göre +5 puan");
  expect(html).not.toMatch(/truncate|line-clamp/);
});

test("no data differs from a real zero and from an unknown legacy count", () => {
  const html = hero(kpi("Toplam Yorum", 0, 31), kpi("Ortalama Duygu", 0, 0), negative);
  expect(html).toContain("veri yok");
  expect(html).not.toContain("0,00 ·");
  expect(hero(negative)).toContain("sisteme alınmış yorumların analizine");
  expect(hero(kpi("Toplam Yorum", 24, 0), kpi("Ortalama Duygu", 0, 0))).toContain("0,00 · dengeli");
  expect(hero(kpi("Toplam Yorum", 24, 0), negative)).not.toContain("+5 puan");
});

test("rounded shares do not manufacture counts for large periods", () => {
  const total = kpi("Toplam Yorum", 2000, 2000);
  expect(hero(total, negative)).not.toContain("2.000 yorumun 500");
  expect(hero(total, { ...negative, negative_count: 510 })).toContain("2.000 yorumun 510'u");
  login("en");
  expect(hero(total, { ...negative, negative_count: 501 })).toContain("25% (501 of 2,000 reviews)");
});

test("candidate dates use local calendar days and the archive keeps the same bounds", () => {
  const today = new Date(2026, 0, 12, 10);
  expect(candidateWindow(new URLSearchParams(), today)).toEqual({
    date_from: "2025-12-14",
    date_to: "2026-01-12",
  });
  const dates = candidateWindow(
    new URLSearchParams("date_from=2026-01-10&date_to=2026-01-11"),
    today,
  );
  const url = new URL(unlinkedArchiveUrl(dates), "https://example.test");
  expect(url.pathname).toBe("/reviews");
  expect(Object.fromEntries(url.searchParams)).toEqual({
    date_from: "2026-01-10",
    date_to: "2026-01-11",
    journey_stages: "ayrilma",
    without_customer_id: "true",
    include_flagged: "false",
  });
  const filters = buildReviewFilterParams({
    ...dates,
    journey_stages: ["ayrilma"],
    without_customer_id: true,
    include_flagged: false,
  });
  expect(filters.get("without_customer_id")).toBe("true");
  expect(filters.get("journey_stages")).toBe("ayrilma");
  expect(filters.get("include_flagged")).toBe("false");
  filters.delete("without_customer_id");
  filters.delete("journey_stages");
  filters.delete("include_flagged");
  expect(filters.toString()).toBe(buildReviewFilterParams(dates).toString());
});

function suggestions(empty = false) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity } },
  });
  const params = new URLSearchParams("date_from=2026-12-01&date_to=2026-12-19&candidate_page=2");
  const dates = candidateWindow(params, new Date());
  const path = `/customers/candidates?${buildReviewFilterParams(dates)}&suggested_only=true&page=2&page_size=5`;
  client.setQueryData<CustomerCandidates>(["intelligence", "acme", path], {
    total: empty ? 0 : 6,
    page: 2,
    page_size: 5,
    unlinked_churn_count: empty ? 0 : 2,
    items: empty
      ? []
      : [
          {
            external_id: "ms-101",
            review_count: 3,
            negative_count: 2,
            churn_intent_count: 1,
            last_review_date: new Date(2026, 11, 12, 10).toISOString(),
          },
        ],
  });
  try {
    return renderToStaticMarkup(
      <QueryClientProvider client={client}>
        <CustomerSuggestions params={params} change={() => {}} />
      </QueryClientProvider>,
    );
  } finally {
    client.clear();
  }
}

test("suggestions explain evidence and expose the same archive link to viewers", () => {
  const html = suggestions();
  expect(html).toContain("Tümünü ekle");
  expect(html).toContain("Listeye ekle: ms-101");
  const text = html.replace(/<[^>]+>/g, "");
  expect(text).toContain("3 yorum · 2 olumsuz · 1 ayrılma ifadesi · son yorum 12 Ara 2026");
  for (const label of ["3 yorum", "2 olumsuz", "1 ayrılma ifadesi", "son yorum 12 Ara 2026"]) {
    expect(html).toMatch(
      new RegExp(
        `<a [^>]*href="/reviews\\?[^"]*customer_external_id=ms-101[^"]*"[^>]*>${label}</a>`,
      ),
    );
  }
  expect(html).toContain("ms-101 · 2 olumsuz: arşivde aç");
  login("tr", "viewer");
  const viewer = suggestions();
  expect(viewer).toContain("ms-101");
  expect(viewer).toContain("without_customer_id=true");
  expect(viewer).toContain("2 ayrılma yorumu");
  expect(viewer).not.toMatch(/Tümünü ekle|Listeye ekle/);
});

test("evidence links open the customer's reviews in the same window and scope", () => {
  const range = { date_from: "2026-12-01", date_to: "2026-12-19" };
  const params = (href: string) =>
    Object.fromEntries(new URL(href, "https://example.test").searchParams);
  const base = {
    ...range,
    customer_external_id: "müşteri@örnek",
    include_flagged: "false",
  };
  expect(params(customerArchiveUrl(range, "müşteri@örnek"))).toEqual(base);
  expect(params(customerArchiveUrl(range, "müşteri@örnek", "negative"))).toEqual({
    ...base,
    sentiment_labels: "NEGATIF",
  });
  expect(params(customerArchiveUrl(range, "müşteri@örnek", "intent"))).toEqual({
    ...base,
    journey_stages: "ayrilma",
  });
  const filters = buildReviewFilterParams({
    ...range,
    customer_external_id: "müşteri@örnek",
    sentiment_labels: ["NEGATIF"],
    include_flagged: false,
  });
  expect(filters.get("customer_external_id")).toBe("müşteri@örnek");
  expect(filters.get("sentiment_labels")).toBe("NEGATIF");
});

test("empty suggestions have no card or empty anonymous section", () => {
  const html = suggestions(true);
  expect(html).toContain("önerilecek müşteri yok");
  expect(html).not.toContain('data-slot="card"');
  expect(html).not.toContain("/reviews?");
});
