import { expect, test } from "@playwright/test";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import {
  dataConnectionErrorCode,
  dataConnectionKeys,
  type CreateDataConnectionInput,
  type DataConnection,
  type DataConnectionRun,
  type UpdateDataConnectionInput,
  useCreateDataConnection,
  useDataConnectionRuns,
  useDataConnections,
  useDeleteDataConnection,
  useSyncDataConnection,
  useUpdateDataConnection,
} from "@/hooks/use-data-connections";

const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
const realFetch = globalThis.fetch;
const root = "/admin/tenants/a/data-connections";
const connection: DataConnection = {
  id: "connection-1",
  kind: "asakai",
  external_account_id: "101",
  streams: ["review", "ticket"],
  status: "active",
  sync_interval_minutes: null,
  last_sync_at: null,
  last_success_at: null,
  last_error: null,
  last_run: null,
};
const run: DataConnectionRun = {
  job_id: "job-1",
  status: "done",
  started_at: "2026-01-01T10:00:00Z",
  finished_at: "2026-01-01T10:01:00Z",
  new_count: 8,
  skipped_existing_count: 2,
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
  globalThis.fetch = async (input, init = {}) => {
    const url = new URL(input instanceof Request ? input.url : input);
    return reply(url.pathname + url.search, init);
  };
}

test("scopes connection lists to each Kurum and histories to both Kurum and connection", async () => {
  for (const tenant of ["a", "b"]) {
    const list = renderHook(() => useDataConnections(tenant));
    const expected = {
      items: [{ ...connection, external_account_id: tenant === "a" ? "101" : "202" }],
    };
    mockApi((path, init) => {
      expect([init.method, path]).toEqual(["GET", `/admin/tenants/${tenant}/data-connections`]);
      return Response.json(expected);
    });
    expect((await list.refetch({ throwOnError: true })).data).toEqual(expected);
    for (const id of ["one", "two"]) {
      const history = renderHook(() => useDataConnectionRuns(tenant, id));
      const items = [{ ...run, job_id: `${tenant}-${id}` }];
      mockApi((path, init) => {
        expect([init.method, path]).toEqual([
          "GET",
          `/admin/tenants/${tenant}/data-connections/${id}/runs?limit=20`,
        ]);
        return Response.json({ items });
      });
      expect((await history.refetch({ throwOnError: true })).data).toEqual({ items });
    }
  }
  expect(client.getQueryData(dataConnectionKeys.list("a"))).toEqual({ items: [connection] });
  for (const tenant of ["a", "b"]) {
    for (const id of ["one", "two"]) {
      expect(client.getQueryData(dataConnectionKeys.runs(tenant, id))).toEqual({
        items: [{ ...run, job_id: `${tenant}-${id}` }],
      });
    }
  }
});

test("creates a connection, changes its schedule and pauses or resumes it on the selected Kurum", async () => {
  const { create, update, remove } = renderHook(() => ({
    create: useCreateDataConnection("a"),
    update: useUpdateDataConnection("a"),
    remove: useDeleteDataConnection("a"),
  }));
  const other = dataConnectionKeys.list("b");
  const list = dataConnectionKeys.list("a");
  client.setQueryData(list, { items: [] });
  client.setQueryData(other, { items: [] });
  const input: CreateDataConnectionInput = {
    kind: "asakai",
    external_account_id: connection.external_account_id,
    streams: connection.streams,
  };
  mockApi((path, init) => {
    expect([path, init.method, JSON.parse(String(init.body))]).toEqual([root, "POST", input]);
    return Response.json(connection, { status: 201 });
  });
  await expect(create.mutateAsync(input)).resolves.toEqual(connection);
  expect(client.getQueryState(list)?.isInvalidated).toBe(true);

  const updates: UpdateDataConnectionInput[] = [
    { sync_interval_minutes: 1440 },
    { sync_interval_minutes: 360 },
    { sync_interval_minutes: null },
    { status: "paused" },
    { status: "active" },
    { streams: ["ticket"] },
  ];
  for (const body of updates) {
    client.setQueryData(list, { items: [connection] });
    const item = { ...connection, ...body };
    mockApi((path, init) => {
      expect([path, init.method, JSON.parse(String(init.body))]).toEqual([
        `${root}/${connection.id}`,
        "PATCH",
        body,
      ]);
      return Response.json(item);
    });
    await expect(update.mutateAsync({ id: connection.id, body })).resolves.toEqual(item);
    expect(client.getQueryState(list)?.isInvalidated).toBe(true);
  }
  client.setQueryData(list, { items: [connection] });
  mockApi((path, init) => {
    expect([path, init.method, init.body]).toEqual([
      `${root}/${connection.id}`,
      "DELETE",
      undefined,
    ]);
    return new Response(null, { status: 204 });
  });
  await expect(remove.mutateAsync(connection.id)).resolves.toBeUndefined();
  expect(client.getQueryState(list)?.isInvalidated).toBe(true);
  expect(client.getQueryState(other)?.isInvalidated).toBe(false);
});

test("a 202 sync refreshes the affected connection history and leaves other histories intact", async () => {
  const sync = renderHook(() => useSyncDataConnection("a"));
  const list = dataConnectionKeys.list("a");
  const history = dataConnectionKeys.runs("a", connection.id);
  const others = [
    dataConnectionKeys.list("b"),
    dataConnectionKeys.runs("a", "two"),
    dataConnectionKeys.runs("b", connection.id),
  ];
  for (const key of [list, history, ...others]) client.setQueryData(key, { items: [] });
  mockApi((path, init) => {
    expect([path, init.method, init.body]).toEqual([
      `${root}/${connection.id}/sync`,
      "POST",
      undefined,
    ]);
    return Response.json({ job_id: run.job_id }, { status: 202 });
  });
  await expect(sync.mutateAsync(connection.id)).resolves.toEqual({ job_id: run.job_id });
  expect(client.getQueryState(list)?.isInvalidated).toBe(true);
  expect(client.getQueryState(history)?.isInvalidated).toBe(true);
  for (const key of others) expect(client.getQueryState(key)?.isInvalidated).toBe(false);
});

test("keeps checking a queued job until its final run appears and refreshes the connection summary", async () => {
  const history = renderHook(() =>
    useDataConnectionRuns("a", connection.id, run.job_id, Date.now()),
  );
  const query = client
    .getQueryCache()
    .find({ queryKey: dataConnectionKeys.runs("a", connection.id) });
  if (
    !query ||
    !("refetchInterval" in query.options) ||
    typeof query.options.refetchInterval !== "function"
  ) {
    throw new Error("Expected a run polling interval");
  }
  const interval = query.options.refetchInterval;
  for (const items of [[], [{ ...run, status: "queued", finished_at: null }]]) {
    mockApi(() => Response.json({ items }));
    await history.refetch({ throwOnError: true });
    expect(interval(query)).toBeGreaterThan(0);
  }
  const listKey = dataConnectionKeys.list("a");
  client.setQueryData(listKey, { items: [connection] });
  mockApi(() => Response.json({ items: [run] }));
  const completed = await history.refetch({ throwOnError: true });
  expect(completed.data?.items).toEqual([run]);
  expect(interval(query)).toBe(false);
  expect(client.getQueryState(listKey)?.isInvalidated).toBe(true);
});

test("maps the API error envelope and stored error codes without exposing unrecognized messages", async () => {
  const { mutateAsync } = renderHook(() => useSyncDataConnection("a"));
  for (const [code, status] of [
    ["source_not_configured", 503],
    ["source_unavailable", 503],
    ["source_tenant_not_found", 404],
    ["no_new_records", 409],
    ["sync_busy", 409],
    ["unrecognized_error", 500],
  ] as const) {
    mockApi(() => Response.json({ code }, { status }));
    const error: unknown = await mutateAsync(connection.id).catch((caught: unknown) => caught);
    expect(error).toMatchObject({ status, body: { code } });
    const expected = code === "unrecognized_error" ? null : code;
    expect(dataConnectionErrorCode(error)).toBe(expected);
    expect(dataConnectionErrorCode(code)).toBe(expected);
  }
});
