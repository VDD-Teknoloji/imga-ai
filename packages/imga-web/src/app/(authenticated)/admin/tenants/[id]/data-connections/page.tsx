"use client";

import { ChevronDown, ChevronLeft, Database, Pause, Play, RefreshCw } from "lucide-react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { Suspense, useId, useState, type FormEvent } from "react";
import { toast } from "sonner";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { useAdminTenants } from "@/hooks/use-admin-tenants";
import {
  dataConnectionErrorCode,
  useCreateDataConnection,
  useDataConnectionRuns,
  useDataConnections,
  useSyncDataConnection,
  useUpdateDataConnection,
  type DataConnection,
  type DataConnectionKind,
} from "@/hooks/use-data-connections";
import { useAuthStore } from "@/lib/auth-store";
import { useTranslation } from "@/lib/i18n/use-translation";

import { BatchesCard } from "./batches";
import { XAuthorVisibilityCard, XBackfillCard } from "./x-authors";

const kindNames = { messai: "MessAI", asakai: "AsakAI" } satisfies Record<
  DataConnectionKind,
  string
>;
const streamChoices = {
  messai: ["conversation_day", "social_comment", "contacts"],
  asakai: ["review", "ticket", "customers"],
} satisfies Record<DataConnectionKind, string[]>;

const selectStyle =
  "border-input bg-background focus-visible:ring-ring h-8 rounded-lg border px-2 text-sm focus-visible:ring-2";

function errorKey(error: unknown) {
  const code = dataConnectionErrorCode(error);
  return code ? `admin.connections.error.${code}` : "admin.error.unexpected";
}

function dateText(value: string | null, locale: string) {
  if (value === null) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "—" : date.toLocaleString(locale);
}

export default function DataConnectionsPage() {
  const isSuperAdmin = useAuthStore((s) => s.user?.is_super_admin ?? false);
  const { t } = useTranslation();
  const { id } = useParams<{ id: string }>();
  if (!isSuperAdmin) {
    return (
      <main className="mx-auto w-full max-w-3xl p-6 md:p-8">
        <div className="bg-card space-y-2 rounded-lg border p-8 text-center">
          <h1 className="text-2xl font-semibold">{t("admin.tenants.forbidden.title")}</h1>
          <p className="text-muted-foreground text-sm">{t("admin.tenants.forbidden.desc")}</p>
        </div>
      </main>
    );
  }
  return <ConnectionsBody key={id} tenantId={id} />;
}

function ConnectionsBody({ tenantId }: { tenantId: string }) {
  const { t } = useTranslation();
  const tenants = useAdminTenants();
  const tenant = tenants.data?.find((item) => item.id === tenantId);
  const list = useDataConnections(tenantId);
  return (
    <main className="mx-auto w-full max-w-4xl space-y-6 p-6 md:p-8">
      <Link
        href="/admin/tenants"
        className="text-muted-foreground hover:text-foreground inline-flex items-center gap-1 text-sm"
      >
        <ChevronLeft className="size-4" aria-hidden />
        {t("admin.tenants.title")}
      </Link>
      <header className="space-y-1">
        <h1 className="flex items-center gap-2 text-2xl font-semibold tracking-tight md:text-3xl">
          <Database className="text-primary size-5 md:size-6" aria-hidden />
          {t("admin.connections.title")}
        </h1>
        <p className="text-muted-foreground text-sm break-all">
          {t("admin.connections.tenant", { tenant: tenant?.name ?? tenantId })}
        </p>
      </header>
      {list.isLoading && <p role="status">{t("common.loading")}</p>}
      {list.isError && <QueryError error={list.error} retry={() => void list.refetch()} />}
      {!list.isError && list.data?.items.length === 0 && (
        <p className="text-muted-foreground rounded-lg border border-dashed p-6 text-sm">
          {t("admin.connections.empty")}
        </p>
      )}
      {list.data?.items.map((connection, index) => (
        <ConnectionCard
          key={connection.id}
          tenantId={tenantId}
          connection={connection}
          initiallyOpen={index === 0}
        />
      ))}
      <CreateConnection tenantId={tenantId} />
      <div className="grid items-start gap-4 md:grid-cols-2">
        <Suspense fallback={<p role="status">{t("common.loading")}</p>}>
          <XAuthorVisibilityCard tenantId={tenantId} />
        </Suspense>
        <XBackfillCard tenantId={tenantId} />
      </div>
      <BatchesCard tenantId={tenantId} />
    </main>
  );
}

function QueryError({ error, retry }: { error: unknown; retry: () => void }) {
  const { t } = useTranslation();
  return (
    <div className="flex flex-wrap items-center gap-3">
      <p role="alert" className="text-destructive text-sm">
        {t(errorKey(error))}
      </p>
      <Button type="button" variant="outline" size="sm" onClick={retry}>
        {t("common.retry")}
      </Button>
    </div>
  );
}

function ConnectionCard({
  tenantId,
  connection,
  initiallyOpen,
}: {
  tenantId: string;
  connection: DataConnection;
  initiallyOpen: boolean;
}) {
  const { t, locale } = useTranslation();
  const [showRuns, setShowRuns] = useState(initiallyOpen);
  const sectionId = useId();
  const intervalId = useId();
  const update = useUpdateDataConnection(tenantId);
  const sync = useSyncDataConnection(tenantId);
  const pending = update.isPending || sync.isPending;
  const paused = connection.status === "paused";
  const interval = connection.sync_interval_minutes;
  const onError = (error: unknown) => toast.error(t(errorKey(error)));

  return (
    <article className="bg-card min-w-0 space-y-4 rounded-lg border p-4 md:p-5">
      <header className="flex flex-wrap items-center gap-2">
        <h2 className="font-semibold">{kindNames[connection.kind]}</h2>
        <Badge variant={connection.status === "error" ? "destructive" : "outline"}>
          <span className="sr-only">{t("admin.connections.status")} </span>
          {t(`admin.connections.state.${connection.status}`)}
        </Badge>
      </header>
      <dl className="grid gap-3 text-sm sm:grid-cols-2">
        <div>
          <dt className="text-muted-foreground">{t("admin.connections.sourceId")}</dt>
          <dd className="font-mono break-all">{connection.external_account_id}</dd>
        </div>
        <div>
          <dt className="text-muted-foreground">{t("admin.connections.streams")}</dt>
          <dd className="break-words">
            {connection.streams
              .map((stream) =>
                streamChoices[connection.kind].includes(stream)
                  ? t(`admin.connections.stream.${stream}`)
                  : stream,
              )
              .join(", ") || "—"}
          </dd>
        </div>
        <div>
          <dt className="text-muted-foreground">{t("admin.connections.lastSync")}</dt>
          <dd>{dateText(connection.last_sync_at, locale)}</dd>
        </div>
        <div>
          <dt className="text-muted-foreground">{t("admin.connections.lastError")}</dt>
          <dd>{connection.last_error ? t(errorKey(connection.last_error)) : "—"}</dd>
        </div>
      </dl>
      <div className="flex flex-wrap items-end gap-3">
        <div className="grid gap-1">
          <Label htmlFor={intervalId}>{t("admin.connections.interval")}</Label>
          <select
            id={intervalId}
            className={selectStyle}
            disabled={pending}
            value={interval ?? ""}
            onChange={(event) =>
              update.mutate(
                {
                  id: connection.id,
                  body: {
                    sync_interval_minutes: event.target.value ? Number(event.target.value) : null,
                  },
                },
                { onError },
              )
            }
          >
            <option value="">{t("admin.connections.off")}</option>
            <option value={1440}>{t("admin.connections.daily")}</option>
            <option value={360}>{t("admin.connections.sixHours")}</option>
            {interval !== null && interval !== 360 && interval !== 1440 && (
              <option value={interval}>{t("admin.connections.minutes", { n: interval })}</option>
            )}
          </select>
        </div>
        <Button
          type="button"
          disabled={pending || paused}
          onClick={() =>
            sync.mutate(connection.id, {
              onSuccess: () => {
                setShowRuns(true);
                toast.success(t("admin.connections.queued"));
              },
              onError,
            })
          }
        >
          <RefreshCw aria-hidden />
          {t("admin.connections.sync")}
        </Button>
        <Button
          type="button"
          variant="outline"
          disabled={pending}
          onClick={() =>
            update.mutate(
              { id: connection.id, body: { status: paused ? "active" : "paused" } },
              { onError },
            )
          }
        >
          {paused ? <Play aria-hidden /> : <Pause aria-hidden />}
          {t(paused ? "admin.connections.resume" : "admin.connections.pause")}
        </Button>
      </div>
      <div className="space-y-2 border-t pt-3">
        <button
          type="button"
          aria-expanded={showRuns}
          aria-controls={sectionId}
          className="hover:text-primary inline-flex items-center gap-1 rounded text-sm font-medium"
          onClick={() => setShowRuns((open) => !open)}
        >
          <ChevronDown className={showRuns ? "size-4" : "size-4 -rotate-90"} aria-hidden />
          {t("admin.connections.runs")}
        </button>
        <div id={sectionId} hidden={!showRuns}>
          {showRuns && (
            <RecentRuns
              tenantId={tenantId}
              id={connection.id}
              expectedJobId={sync.data?.job_id}
              submittedAt={sync.submittedAt}
            />
          )}
        </div>
      </div>
    </article>
  );
}

const runStatusKeys = new Map(
  Object.entries({
    pending: "analyze.trendyol.status.queued",
    queued: "analyze.trendyol.status.queued",
    running: "admin.connections.running",
    fetching: "analyze.trendyol.status.fetching",
    delivering: "analyze.trendyol.status.delivering",
    done: "analyze.trendyol.status.done",
    completed: "analyze.trendyol.status.done",
    succeeded: "analyze.trendyol.status.done",
    empty: "analyze.trendyol.status.empty",
    failed: "analyze.trendyol.status.failed",
  }),
);

function RecentRuns({
  tenantId,
  id,
  expectedJobId,
  submittedAt,
}: {
  tenantId: string;
  id: string;
  expectedJobId?: string;
  submittedAt: number;
}) {
  const { t, locale } = useTranslation();
  const runs = useDataConnectionRuns(tenantId, id, expectedJobId, submittedAt);
  return (
    <>
      {runs.isLoading && (
        <p role="status" className="text-muted-foreground text-sm">
          {t("common.loading")}
        </p>
      )}
      {runs.isError && <QueryError error={runs.error} retry={() => void runs.refetch()} />}
      {!runs.isError && runs.data?.items.length === 0 && (
        <p className="text-muted-foreground text-sm">{t("admin.connections.noRuns")}</p>
      )}
      {runs.data && runs.data.items.length > 0 && (
        <Table aria-label={t("admin.connections.runs")}>
          <TableHeader>
            <TableRow>
              {["jobId", "status", "newCount", "skipped", "started", "finished"].map((field) => (
                <TableHead key={field} scope="col">
                  {t(`admin.connections.${field}`)}
                </TableHead>
              ))}
            </TableRow>
          </TableHeader>
          <TableBody>
            {runs.data.items.map((run) => {
              const statusKey = runStatusKeys.get(run.status);
              return (
                <TableRow key={run.job_id}>
                  <TableCell className="font-mono text-xs">{run.job_id}</TableCell>
                  <TableCell>{statusKey ? t(statusKey) : run.status}</TableCell>
                  <TableCell>{run.new_count}</TableCell>
                  <TableCell>{run.skipped_existing_count}</TableCell>
                  <TableCell>{dateText(run.started_at, locale)}</TableCell>
                  <TableCell>{dateText(run.finished_at, locale)}</TableCell>
                </TableRow>
              );
            })}
          </TableBody>
        </Table>
      )}
    </>
  );
}

function CreateConnection({ tenantId }: { tenantId: string }) {
  const { t } = useTranslation();
  const create = useCreateDataConnection(tenantId);
  const [kind, setKind] = useState<DataConnectionKind>("messai");
  const [sourceId, setSourceId] = useState("");
  const [streams, setStreams] = useState(() => streamChoices.messai.slice(0, 2));
  const canSubmit = Boolean(sourceId.trim()) && streams.length > 0 && !create.isPending;

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!canSubmit) return;
    create.mutate(
      { kind, external_account_id: sourceId.trim(), streams },
      {
        onSuccess: () => {
          setSourceId("");
          toast.success(t("admin.connections.created"));
        },
        onError: (error) => toast.error(t(errorKey(error))),
      },
    );
  }

  return (
    <form onSubmit={submit} className="bg-card space-y-4 rounded-lg border p-4 md:p-5">
      <h2 className="font-semibold">{t("admin.connections.addTitle")}</h2>
      <div className="grid gap-4 sm:grid-cols-2">
        <div className="grid content-start gap-2">
          <Label htmlFor="new-connection-kind">{t("admin.connections.kind")}</Label>
          <select
            id="new-connection-kind"
            className={selectStyle}
            value={kind}
            disabled={create.isPending}
            onChange={(event) => {
              const value = event.target.value;
              if (value === "messai" || value === "asakai") {
                setKind(value);
                setSourceId("");
                setStreams(streamChoices[value].slice(0, 2));
              }
            }}
          >
            <option value="messai">{kindNames.messai}</option>
            <option value="asakai">{kindNames.asakai}</option>
          </select>
        </div>
        <div className="grid gap-2">
          <Label htmlFor="new-connection-source">{t("admin.connections.sourceId")}</Label>
          <Input
            id="new-connection-source"
            aria-describedby="new-connection-source-hint"
            value={sourceId}
            required
            disabled={create.isPending}
            autoComplete="off"
            spellCheck={false}
            inputMode={kind === "asakai" ? "numeric" : "text"}
            pattern={
              kind === "asakai"
                ? "[0-9]+"
                : "[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
            }
            onChange={(event) => setSourceId(event.target.value)}
            onBlur={() => setSourceId(sourceId.trim())}
          />
          <p id="new-connection-source-hint" className="text-muted-foreground text-xs">
            {t(
              kind === "messai"
                ? "admin.connections.messaiIdHint"
                : "admin.connections.asakaiIdHint",
            )}
          </p>
        </div>
      </div>
      <fieldset disabled={create.isPending} className="space-y-2">
        <legend className="text-sm font-medium">{t("admin.connections.streams")}</legend>
        <div className="flex flex-wrap gap-x-4 gap-y-2">
          {streamChoices[kind].map((stream) => (
            <label key={stream} className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={streams.includes(stream)}
                className="accent-primary"
                onChange={(event) =>
                  setStreams(
                    event.target.checked
                      ? [...streams, stream]
                      : streams.filter((item) => item !== stream),
                  )
                }
              />
              {t(`admin.connections.stream.${stream}`)}
            </label>
          ))}
        </div>
      </fieldset>
      <Button type="submit" disabled={!canSubmit}>
        {t("admin.connections.add")}
      </Button>
    </form>
  );
}
