import { test as base, expect } from "@playwright/test";
import { createServer } from "node:http";
import { once } from "node:events";

import type { AuditConfig, AuditDetail, AuditSummary } from "@/hooks/use-digital-audits";
import type { MeResponse } from "@/lib/types";

export { expect };

export const auditConfig: AuditConfig = {
  enabled: true,
  qualities: [
    { key: "standard", model: "model-standart", max_budget_usd: 5 },
    { key: "high", model: "model-yuksek", max_budget_usd: 10 },
  ],
  max_minutes: 75,
  max_competitors: 3,
};

export function makeAudit(overrides: Partial<AuditDetail> = {}): AuditDetail {
  return {
    id: "audit-1",
    target_host: "ornek.com",
    target_url: "https://ornek.com",
    competitors: [],
    notes: "",
    mode: "full",
    quality: "standard",
    model: "model-standart",
    language: "tr",
    status: "succeeded",
    cancel_requested: false,
    phase: null,
    usage: {
      input_tokens: 0,
      output_tokens: 0,
      cache_read_tokens: 0,
      cache_write_tokens: 0,
      cost_usd: 0,
      turns: 0,
    },
    error_code: null,
    error_message: null,
    artifacts: [],
    created_by_email: "yonetim@ornek.com",
    created_at: "2026-01-01T10:00:00Z",
    started_at: "2026-01-01T10:01:00Z",
    finished_at: "2026-01-01T10:21:12Z",
    summary: null,
    activity: [],
    ...overrides,
  };
}

type AuditScenario = {
  config?: AuditConfig;
  items?: AuditSummary[];
  details?: AuditDetail[];
  isSuperAdmin?: boolean;
};

export const test = base.extend<
  {
    openAudits: (scenario?: AuditScenario) => Promise<void>;
  },
  { auditOrigin: string }
>({
  auditOrigin: [
    async ({}, provide) => {
      const previousApi = process.env.NEXT_PUBLIC_API_URL;
      process.env.NEXT_PUBLIC_API_URL = "/mock-api";
      const { default: next } = await import("next");
      const app = next({
        dev: true,
        webpack: true,
        hostname: "127.0.0.1",
      });
      const server = createServer(app.getRequestHandler());
      try {
        await app.prepare();
        server.listen(0, "127.0.0.1");
        await once(server, "listening");
        const address = server.address();
        if (!address || typeof address === "string")
          throw new Error("Test sunucusu başlatılamadı.");
        const origin = `http://127.0.0.1:${address.port}`;
        const response = await fetch(`${origin}/admin/digital-audits`);
        if (!response.ok) throw new Error(`Denetim sayfası derlenemedi (${response.status}).`);
        await provide(origin);
      } finally {
        server.closeAllConnections();
        server.close();
        await app.close();
        if (previousApi === undefined) delete process.env.NEXT_PUBLIC_API_URL;
        else process.env.NEXT_PUBLIC_API_URL = previousApi;
      }
    },
    { scope: "worker", timeout: 120_000 },
  ],
  openAudits: async ({ context, page, auditOrigin }, provide) => {
    await provide(
      async ({ config = auditConfig, items = [], details = [], isSuperAdmin = true } = {}) => {
        const user: MeResponse = {
          user: {
            id: "user-1",
            full_name: "Yönetici",
            email: "yonetim@ornek.com",
            is_super_admin: isSuperAdmin,
          },
          active_context: {
            tenant_id: "kurum-1",
            tenant_name: "Örnek Kurum",
            tenant_slug: "ornek",
            role: "tenant_admin",
            language: "tr",
          },
          available_tenants: [],
        };
        await context.route("**/mock-api/**", async (route) => {
          const path = new URL(route.request().url()).pathname;
          const endpoint = "/mock-api/admin/digital-audits";
          if (path === "/mock-api/auth/me") return route.fulfill({ json: user });
          if (path === endpoint + "/config") return route.fulfill({ json: config });
          if (path === endpoint && route.request().method() === "GET")
            return route.fulfill({ json: { items } });
          const detail = details.find((audit) => path === endpoint + "/" + audit.id);
          if (detail && route.request().method() === "GET") return route.fulfill({ json: detail });
          return route.fulfill({ status: 404, json: {} });
        });
        await page.goto(`${auditOrigin}/admin/digital-audits`);
      },
    );
  },
});
