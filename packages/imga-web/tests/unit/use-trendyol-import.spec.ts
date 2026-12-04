import { expect, test } from "@playwright/test";
import { QueryClient, QueryClientProvider, QueryObserver } from "@tanstack/react-query";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import {
  type TrendyolConnection,
  type TrendyolJob,
  trendyolErrorCode,
  trendyolKeys,
  useDeleteTrendyolConnection,
  useSaveTrendyolConnection,
  useStartTrendyolImport,
  useTrendyolConnection,
  useTrendyolJob,
  useTrendyolRuns,
  useUploadTrendyolReviews,
} from "@/hooks/use-trendyol-import";
import { ApiError } from "@/lib/api-client";
import { useAuthStore } from "@/lib/auth-store";

const root = "/tenants/me/analyze/trendyol-import";
const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
const realFetch = globalThis.fetch;
const connection: TrendyolConnection = {
  connected: true,
  seller_id: "101",
  display_name: null,
  sync_interval_minutes: null,
  last_sync_at: null,
  last_success_at: null,
  last_error: null,
};
const job: TrendyolJob = {
  status: "queued",
  stage: "queued",
  fetched: { questions: 0, claims: 0 },
  new_count: 0,
  skipped_existing_count: 0,
  batch_job_id: null,
  error_code: null,
  partial: false,
};

test.afterEach(() => {
  globalThis.fetch = realFetch;
  useAuthStore.setState(useAuthStore.getInitialState());
  client.clear();
});

function renderHook<T>(useSubject: () => T, tenant: string | null = "a"): T {
  const initial = useAuthStore.getInitialState();
  const previous = initial.activeContext;
  let result!: T;
  function Probe() {
    result = useSubject();
    return null;
  }
  try {
    initial.activeContext = tenant
      ? {
          tenant_id: tenant,
          tenant_name: tenant,
          tenant_slug: tenant,
          role: "tenant_admin",
          language: "tr",
        }
      : null;
    useAuthStore.setState({ activeContext: initial.activeContext });
    renderToStaticMarkup(createElement(QueryClientProvider, { client }, createElement(Probe)));
    return result;
  } finally {
    initial.activeContext = previous;
  }
}

function mockApi(reply: (path: string, init: RequestInit) => Response | Promise<Response>) {
  globalThis.fetch = async (input, init) => {
    const url = new URL(input instanceof Request ? input.url : input);
    return reply(url.pathname + url.search, init ?? {});
  };
}

test("reads connections and history using isolated active-Kurum query keys", async () => {
  const calls: string[] = [];
  let seller = "101";
  mockApi((path) => {
    calls.push(path);
    return Response.json(path.endsWith("/connection") ? { ...connection, seller_id: seller } : []);
  });
  for (const tenant of ["a", "b"]) {
    const hooks = renderHook(
      () => ({
        connection: useTrendyolConnection(),
        runs: useTrendyolRuns(),
        job: useTrendyolJob(null),
      }),
      tenant,
    );
    await hooks.connection.refetch();
    await hooks.runs.refetch();
    expect(client.getQueryData(trendyolKeys.runs(tenant))).toEqual([]);
    expect(hooks.job.isEnabled).toBe(false);
    seller = "202";
  }
  expect(client.getQueryData(trendyolKeys.connection("a"))).toEqual(connection);
  expect(client.getQueryData(trendyolKeys.connection("b"))).toEqual({
    ...connection,
    seller_id: "202",
  });
  expect(calls).toEqual([
    `${root}/connection`,
    `${root}/runs?limit=20`,
    `${root}/connection`,
    `${root}/runs?limit=20`,
  ]);
  const withoutTenant = renderHook(
    () => [useTrendyolConnection(), useTrendyolRuns(), useTrendyolJob("1")],
    null,
  );
  expect(withoutTenant.every((query) => !query.isEnabled)).toBe(true);
});

test("blocks stale reads and writes after the active tenant changes", async () => {
  const calls: string[] = [];
  mockApi((path) => {
    calls.push(path);
    throw new Error(`Unexpected request ${path}`);
  });
  const old = renderHook(() => ({
    remove: useDeleteTrendyolConnection(),
    runs: useTrendyolRuns(),
  }));
  renderHook(() => useTrendyolRuns(), "b");
  await expect(old.remove.mutateAsync()).rejects.toThrow("inactive tenant");
  await expect(old.runs.refetch({ throwOnError: true })).rejects.toThrow("inactive tenant");
  expect(calls).toEqual([]);
});

test("cancels a credential PUT replay when the tenant changes during a 401 refresh", async () => {
  const refreshStarted = Promise.withResolvers<void>();
  const refresh = Promise.withResolvers<Response>();
  let sent = 0;
  mockApi((path, init) => {
    if (path === "/auth/refresh") {
      refreshStarted.resolve();
      return refresh.promise;
    }
    expect(path).toBe(`${root}/connection`);
    init.signal?.throwIfAborted();
    sent += 1;
    return sent === 1 ? Response.json({}, { status: 401 }) : Response.json(connection);
  });
  const save = renderHook(() => useSaveTrendyolConnection());
  const result = save.mutateAsync({
    seller_id: "101",
    api_key: "test-key",
    api_secret: "test-secret",
  });
  await refreshStarted.promise;
  renderHook(() => useTrendyolRuns(), "b");
  refresh.resolve(Response.json({}));
  await expect(result).rejects.toMatchObject({ name: "AbortError" });
  expect(sent).toBe(1);
  expect(client.getQueryData(trendyolKeys.connection("a"))).toBeUndefined();
});

test("saves credentials in the PUT body, updates the active connection and handles DELETE 204", async () => {
  const calls: Array<[string, string | undefined, BodyInit | null | undefined]> = [];
  mockApi((path, init) => {
    calls.push([path, init.method, init.body]);
    return init.method === "DELETE"
      ? new Response(null, { status: 204 })
      : Response.json(connection);
  });
  client.setQueryData(trendyolKeys.connection("a"), { ...connection, connected: false });
  client.setQueryData(trendyolKeys.connection("b"), connection);
  client.setQueryData(trendyolKeys.runs("a"), []);
  const hooks = renderHook(() => ({
    save: useSaveTrendyolConnection(),
    remove: useDeleteTrendyolConnection(),
  }));
  const input = {
    seller_id: "101",
    api_key: "test-key",
    api_secret: "test-secret",
    sync_interval_minutes: 1440,
  };
  await hooks.save.mutateAsync(input);
  expect(client.getQueryData(trendyolKeys.connection("a"))).toEqual(connection);
  expect(client.getQueryState(trendyolKeys.connection("b"))?.isInvalidated).toBe(false);
  await hooks.remove.mutateAsync();
  expect(client.getQueryState(trendyolKeys.runs("a"))?.isInvalidated).toBe(true);
  expect(calls).toEqual([
    [`${root}/connection`, "PUT", JSON.stringify(input)],
    [`${root}/connection`, "DELETE", undefined],
  ]);
});

test("starts a manual import using JSON and uploads reviews as multipart file", async () => {
  const calls: Array<[string, RequestInit]> = [];
  mockApi((path, init) => {
    calls.push([path, init]);
    return Response.json({ job_id: `run-${calls.length}` }, { status: 202 });
  });
  const hooks = renderHook(() => ({
    start: useStartTrendyolImport(),
    upload: useUploadTrendyolReviews(),
  }));
  await expect(
    hooks.start.mutateAsync({
      kinds: ["questions", "claims"],
      lookback_days: 90,
      auto_create_tickets: false,
    }),
  ).resolves.toEqual({ job_id: "run-1" });
  const file = new File(["review\nexample"], "reviews.csv", { type: "text/csv" });
  await expect(hooks.upload.mutateAsync(file)).resolves.toEqual({ job_id: "run-2" });
  expect(calls.map(([path, init]) => [path, init.method])).toEqual([
    [root, "POST"],
    [`${root}/reviews-file`, "POST"],
  ]);
  expect(calls[0]?.[1].body).toBe(
    JSON.stringify({
      kinds: ["questions", "claims"],
      lookback_days: 90,
      auto_create_tickets: false,
    }),
  );
  const form = calls[1]?.[1].body;
  expect(form).toBeInstanceOf(FormData);
  if (!(form instanceof FormData)) throw new Error("Expected a multipart upload");
  expect(Array.from(form.keys())).toEqual(["file"]);
  expect(form.get("file")).toBe(file);
  expect(new Headers(calls[1]?.[1].headers).has("content-type")).toBe(false);
});

test("accepts an omitted or disabled schedule and only whole minute intervals from 60 to 10080", async () => {
  const saved: unknown[] = [];
  mockApi((_path, init) => {
    saved.push(JSON.parse(String(init.body)));
    return Response.json(connection);
  });
  const { mutateAsync } = renderHook(() => useSaveTrendyolConnection());
  const credentials = { seller_id: "101", api_key: "test-key", api_secret: "test-secret" };
  for (const minutes of [undefined, null, 60, 1440, 10_080]) {
    await mutateAsync({ ...credentials, sync_interval_minutes: minutes });
  }
  for (const minutes of [59, 60.5, 10_081, NaN, Infinity]) {
    await expect(
      mutateAsync({ ...credentials, sync_interval_minutes: minutes }),
    ).rejects.toMatchObject({
      body: { code: "invalid_request" },
    });
  }
  expect(saved).toEqual([
    credentials,
    ...[null, 60, 1440, 10_080].map((minutes) => ({
      ...credentials,
      sync_interval_minutes: minutes,
    })),
  ]);
});

test("sends the server defaults as an empty import body and accepts boolean Ticket opt-in", async () => {
  const requests: unknown[] = [];
  mockApi((_path, init) => {
    requests.push(JSON.parse(String(init.body)));
    return Response.json({ job_id: "accepted" }, { status: 202 });
  });
  const { mutateAsync } = renderHook(() => useStartTrendyolImport());
  await mutateAsync({});
  await mutateAsync({ kinds: ["claims"], auto_create_tickets: true });
  expect(requests).toEqual([{}, { kinds: ["claims"], auto_create_tickets: true }]);
});

test("returns both accepted job IDs while history is still refreshing", async () => {
  const history = Promise.withResolvers<never[]>();
  const key = trendyolKeys.runs("a");
  client.setQueryData(key, []);
  const observer = new QueryObserver(client, {
    queryKey: key,
    queryFn: () => history.promise,
    staleTime: Infinity,
  });
  const unsubscribe = observer.subscribe(() => {});
  try {
    mockApi(() => Response.json({ job_id: "accepted" }, { status: 202 }));
    const hooks = renderHook(() => ({
      start: useStartTrendyolImport(),
      upload: useUploadTrendyolReviews(),
    }));
    const accepted = Promise.all([
      hooks.start.mutateAsync({
        kinds: ["questions"],
        lookback_days: 90,
        auto_create_tickets: false,
      }),
      hooks.upload.mutateAsync(new File(["review"], "reviews.csv")),
    ]);
    await expect.poll(() => client.isMutating(), { timeout: 2000 }).toBe(0);
    expect(await accepted).toEqual([{ job_id: "accepted" }, { job_id: "accepted" }]);
    expect(client.getQueryState(key)?.fetchStatus).toBe("fetching");
  } finally {
    history.resolve([]);
    unsubscribe();
  }
});

test("polls every two seconds through transient failures and stops at completion or 404", async () => {
  let response: () => Response;
  mockApi((path) => {
    expect(path).toBe(`${root}/jobs/job%2F1`);
    return response();
  });
  const current = renderHook(() => useTrendyolJob("job/1"));
  const query = client.getQueryCache().find({ queryKey: trendyolKeys.job("a", "job/1") });
  if (
    !query ||
    !("refetchInterval" in query.options) ||
    typeof query.options.refetchInterval !== "function"
  ) {
    throw new Error("Expected a polling query");
  }
  const interval = query.options.refetchInterval;
  expect(interval(query)).toBe(2000);
  for (const status of ["queued", "fetching", "delivering", "done", "empty", "failed"] as const) {
    response = () => Response.json({ ...job, status, stage: status });
    expect((await current.refetch()).data).toMatchObject({ status, stage: status });
    expect(interval(query)).toBe(["done", "empty", "failed"].includes(status) ? false : 2000);
  }
  response = () => Response.json(job);
  await current.refetch();
  for (const httpStatus of [503, 429, 403, 404, 422]) {
    response = () => Response.json({}, { status: httpStatus });
    const { data, error } = await current.refetch();
    expect(data).toEqual(job);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status: httpStatus });
    expect(interval(query)).toBe([503, 429].includes(httpStatus) ? 2000 : false);
  }
});

test("exposes known API error codes while ignoring unrecognized error text", async () => {
  const responses = [
    [422, "trendyol_auth_failed"],
    [422, "trendyol_forbidden"],
    [422, "trendyol_rate_limited"],
    [422, "trendyol_unavailable"],
    [422, "trendyol_bad_file"],
    [422, "invalid_request"],
    [404, "connection_not_found"],
    [404, "run_not_found"],
    [409, "sync_busy"],
  ] as const;
  const { mutateAsync } = renderHook(() => useStartTrendyolImport());
  for (const [status, code] of responses) {
    mockApi(() => Response.json({ code }, { status }));
    const error: unknown = await mutateAsync({}).catch((caught: unknown) => caught);
    expect(error).toMatchObject({ status, body: { code } });
    expect(trendyolErrorCode(error)).toBe(code);
    expect(trendyolErrorCode(new ApiError(status, "", { detail: { code } }))).toBeNull();
  }
  expect(trendyolErrorCode(new ApiError(500, "", { code: "unrecognized" }))).toBeNull();
});

test("reads asynchronous failures and optional per-kind stats from a successful job response", async () => {
  const current = renderHook(() => useTrendyolJob("1"));
  for (const code of [
    "connection_removed",
    "credential_changed",
    "sync_failed",
    "batch_missing",
    "batch_not_completed",
    "no_new_records",
    "trendyol_rate_limited",
  ]) {
    const status = code === "no_new_records" ? "empty" : "failed";
    mockApi(() => Response.json({ ...job, status, stage: status, error_code: code }));
    const { data, error } = await current.refetch();
    expect(error).toBeNull();
    expect(trendyolErrorCode(data?.error_code)).toBe(code);
    expect(data?.stats).toBeUndefined();
  }
  const stats = { truncated: true, errors: { claims: "trendyol_rate_limited" } };
  mockApi(() => Response.json({ ...job, status: "done", stage: "done", partial: true, stats }));
  expect((await current.refetch()).data?.stats).toEqual(stats);
  expect(trendyolErrorCode("unknown_worker_error")).toBeNull();
});
