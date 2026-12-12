import { expect, test } from "@playwright/test";
import { QueryClient, QueryClientProvider, type QueryKey } from "@tanstack/react-query";
import { resolveObjectURL } from "node:buffer";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import {
  type AuditArtifact,
  type AuditConfig,
  type AuditDetail,
  type CreateAuditInput,
  digitalAuditErrorCode,
  digitalAuditKeys,
  downloadAuditArtifact,
  useCancelDigitalAudit,
  useCreateDigitalAudit,
  useDeleteDigitalAudit,
  useDigitalAudit,
  useDigitalAuditConfig,
  useDigitalAudits,
} from "@/hooks/use-digital-audits";

const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
const realFetch = globalThis.fetch;
const root = "/admin/digital-audits";
const audit: AuditDetail = {
  id: "denetim/1",
  target_url: "https://ornek.com",
  target_host: "ornek.com",
  competitors: [],
  notes: "",
  mode: "full",
  quality: "standard",
  model: "model-1",
  language: "tr",
  status: "queued",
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
  created_by_email: null,
  created_at: "2026-01-01T10:00:00Z",
  started_at: null,
  finished_at: null,
  summary: null,
  activity: [],
};
const itemPath = `${root}/denetim%2F1`;
const input: CreateAuditInput = {
  url: audit.target_url,
  competitors: ["https://rakip.ornek.com"],
  notes: "Ürün kategorileri",
  mode: "quick",
  quality: "high",
  language: "tr",
};

test.afterEach(() => {
  globalThis.fetch = realFetch;
  client.clear();
});

function renderHook<T>(useValue: () => T): T {
  let value!: T;
  function Probe() {
    value = useValue();
    return null;
  }
  renderToStaticMarkup(createElement(QueryClientProvider, { client }, createElement(Probe)));
  return value;
}

function mockApi(reply: (path: string, init: RequestInit) => Response) {
  globalThis.fetch = async (request, init = {}) => {
    expect(init.credentials).toBe("include");
    const url = new URL(request instanceof Request ? request.url : request);
    return reply(url.pathname + url.search, init);
  };
}

test("reads the configuration, history and selected detail through authenticated GET requests", async () => {
  const config: AuditConfig = {
    enabled: true,
    qualities: [{ key: "standard", model: "model-1", max_budget_usd: 2 }],
    max_minutes: 75,
    max_competitors: 3,
  };
  const calls: string[] = [];
  mockApi((path, init) => {
    expect(init.method).toBe("GET");
    expect(init.body).toBeUndefined();
    expect(init.signal).toBeInstanceOf(AbortSignal);
    calls.push(path);
    if (path === root) return Response.json({ items: [audit] });
    if (path === itemPath) return Response.json(audit);
    return Response.json(config);
  });
  const configQuery = renderHook(useDigitalAuditConfig);
  const list = renderHook(useDigitalAudits);
  const detail = renderHook(() => useDigitalAudit(audit.id, true));
  expect((await configQuery.refetch({ throwOnError: true })).data).toEqual(config);
  expect((await list.refetch({ throwOnError: true })).data).toEqual({ items: [audit] });
  expect((await detail.refetch({ throwOnError: true })).data).toEqual(audit);
  expect(calls).toEqual([`${root}/config`, root, itemPath]);
  expect(renderHook(() => useDigitalAudit(null, true)).isEnabled).toBe(false);
});

test("creates, cancels and deletes with the specified payloads and refreshes only the affected data", async () => {
  const create = renderHook(useCreateDigitalAudit);
  const cancel = renderHook(useCancelDigitalAudit);
  const remove = renderHook(useDeleteDigitalAudit);
  const detail = digitalAuditKeys.detail(audit.id);
  const other = digitalAuditKeys.detail("denetim-2");
  client.setQueryData(other, { ...audit, id: "denetim-2" });
  client.setQueryData(digitalAuditKeys.list, { items: [] });
  mockApi((path, init) => {
    expect([path, init.method, JSON.parse(String(init.body))]).toEqual([root, "POST", input]);
    return Response.json(audit, { status: 201 });
  });
  await expect(create.mutateAsync(input)).resolves.toEqual(audit);
  expect(client.getQueryData(detail)).toEqual(audit);
  expect(client.getQueryState(digitalAuditKeys.list)?.isInvalidated).toBe(true);

  const cancelled: AuditDetail = { ...audit, status: "cancelled" };
  client.setQueryData(digitalAuditKeys.list, { items: [audit] });
  mockApi((path, init) => {
    expect([path, init.method, init.body]).toEqual([`${itemPath}/cancel`, "POST", undefined]);
    return Response.json(cancelled, { status: 202 });
  });
  await expect(cancel.mutateAsync(audit.id)).resolves.toEqual(cancelled);
  expect(client.getQueryData(detail)).toEqual(cancelled);
  expect(client.getQueryState(digitalAuditKeys.list)?.isInvalidated).toBe(true);

  client.setQueryData(digitalAuditKeys.list, { items: [cancelled] });
  mockApi((path, init) => {
    expect([path, init.method, init.body]).toEqual([itemPath, "DELETE", undefined]);
    return new Response(null, { status: 204 });
  });
  await expect(remove.mutateAsync(audit.id)).resolves.toBeUndefined();
  expect(client.getQueryData(detail)).toBeUndefined();
  expect(client.getQueryState(digitalAuditKeys.list)?.isInvalidated).toBe(true);
  expect(client.getQueryState(other)?.isInvalidated).toBe(false);
});

test("maps known request codes in both API envelopes and ignores unknown codes", async () => {
  const create = renderHook(useCreateDigitalAudit);
  const remove = renderHook(useDeleteDigitalAudit);
  for (const [code, status] of [
    ["invalid_url", 422],
    ["invalid_competitors", 422],
    ["invalid_notes", 422],
    ["queue_full", 409],
    ["audit_runner_unconfigured", 503],
    ["audit_active", 409],
    ["unknown_error", 500],
  ] as const) {
    for (const body of [{ code }, { detail: { code } }]) {
      mockApi(() => Response.json(body, { status }));
      const mutation =
        code === "audit_active" ? remove.mutateAsync(audit.id) : create.mutateAsync(input);
      const error: unknown = await mutation.catch((cause: unknown) => cause);
      expect(error).toMatchObject({ status, body });
      expect(digitalAuditErrorCode(error)).toBe(code === "unknown_error" ? null : code);
    }
  }
  expect(digitalAuditErrorCode(new Error("queue_full"))).toBeNull();
});

function interval(key: QueryKey) {
  const query = client.getQueryCache().find({ queryKey: key, exact: true });
  if (
    !query ||
    !("refetchInterval" in query.options) ||
    typeof query.options.refetchInterval !== "function"
  ) {
    throw new Error("Expected a polling interval callback");
  }
  return query.options.refetchInterval(query);
}

test("polls the history at five seconds for queued and running jobs and stops after the last one finishes", () => {
  renderHook(useDigitalAudits);
  const key = digitalAuditKeys.list;
  expect(interval(key)).toBe(false);
  for (const status of ["queued", "running", "succeeded", "failed", "cancelled"] as const) {
    client.setQueryData(key, {
      items: [
        { ...audit, status: "succeeded" },
        { ...audit, status },
      ],
    });
    expect(interval(key)).toBe(status === "queued" || status === "running" ? 5_000 : false);
  }
  client.setQueryData(key, { items: [] });
  expect(interval(key)).toBe(false);
});

test("polls the open detail while another job runs and finishes the last active detail refresh", () => {
  const key = digitalAuditKeys.detail(audit.id);
  renderHook(() => useDigitalAudit(audit.id, true));
  client.setQueryData(key, { ...audit, status: "succeeded" });
  expect(interval(key)).toBe(5_000);
  renderHook(() => useDigitalAudit(audit.id, false));
  expect(interval(key)).toBe(false);
  for (const status of ["queued", "running"] as const) {
    client.setQueryData(key, { ...audit, status });
    expect(interval(key)).toBe(5_000);
  }
  client.setQueryData(key, { ...audit, status: "cancelled" });
  expect(interval(key)).toBe(false);
});

test("saves the authenticated bytes as a binary download with the artifact filename and revokes the URL", async () => {
  const bytes = "<html>Sunum</html>";
  const anchor = {
    download: "",
    href: "",
    clicks: 0,
    removed: false,
    click() {
      this.clicks++;
    },
    remove() {
      this.removed = true;
    },
  };
  const originalDocument = Object.getOwnPropertyDescriptor(globalThis, "document");
  Object.defineProperty(globalThis, "document", {
    configurable: true,
    value: {
      createElement(tag: string) {
        expect(tag).toBe("a");
        return anchor;
      },
      body: {
        appendChild(node: unknown) {
          expect(node).toBe(anchor);
        },
      },
    },
  });
  try {
    const artifacts = [
      { name: "deck.html", kind: "deck", filename: "ornek-sunum.html", size: bytes.length },
      { name: "evidence.md", kind: "evidence", filename: "", size: 0 },
      { name: "brief.md", kind: "brief", filename: "", size: 0 },
    ] as const satisfies readonly AuditArtifact[];
    for (const [index, artifact] of artifacts.entries()) {
      mockApi((path, init) => {
        expect([path, init.method ?? "GET"]).toEqual([`${itemPath}/files/${artifact.name}`, "GET"]);
        return new Response(bytes, { headers: { "Content-Type": "text/html" } });
      });
      await downloadAuditArtifact(audit.id, artifact);
      expect(anchor.download).toBe(artifact.filename || artifact.name);
      expect(anchor.clicks).toBe(index + 1);
      expect(anchor.removed).toBe(true);
      const blob = resolveObjectURL(anchor.href);
      expect(blob?.type).toBe("application/octet-stream");
      expect(await blob?.text()).toBe(bytes);
      await expect.poll(() => resolveObjectURL(anchor.href)).toBeUndefined();
    }
    mockApi(() => new Response(null, { status: 403 }));
    await expect(downloadAuditArtifact(audit.id, artifacts[0])).rejects.toMatchObject({
      status: 403,
    });
    expect(anchor.clicks).toBe(artifacts.length);
  } finally {
    if (originalDocument) Object.defineProperty(globalThis, "document", originalDocument);
    else Reflect.deleteProperty(globalThis, "document");
  }
});
