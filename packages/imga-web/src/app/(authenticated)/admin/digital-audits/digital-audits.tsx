"use client";

import { Globe, X } from "lucide-react";
import { useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Sheet, SheetClose, SheetContent, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import {
  type AuditStatus,
  type AuditSummary,
  isActiveAudit,
  useDigitalAudit,
  useDigitalAuditConfig,
  useDigitalAudits,
} from "@/hooks/use-digital-audits";
import { formatFullDate } from "@/lib/date-format";

import { AuditDetailPanel } from "./audit-detail";
import { AuditForm } from "./audit-form";
import { formatAuditCost, formatAuditDuration, useAuditClock } from "./audit-format";

const statuses = {
  queued: { label: "Sırada", variant: "outline" },
  running: { label: "Çalışıyor", variant: "default" },
  succeeded: { label: "Tamamlandı", variant: "secondary" },
  failed: { label: "Başarısız", variant: "destructive" },
  cancelled: { label: "İptal edildi", variant: "outline" },
} as const satisfies Record<AuditStatus, { label: string; variant: string }>;

function StatusBadge({ audit }: { audit: AuditSummary }) {
  const { label, variant } = statuses[audit.status];
  return (
    <Badge variant={variant}>
      {audit.status === "running" && audit.cancel_requested ? "İptal ediliyor" : label}
    </Badge>
  );
}

function AuditDuration({ audit }: { audit: AuditSummary }) {
  const now = useAuditClock(audit.status === "running");
  return audit.status === "queued" ? "-" : formatAuditDuration(audit, now);
}

function AuditTable({
  items,
  selectedId,
  onSelect,
}: {
  items: AuditSummary[];
  selectedId: string | null;
  onSelect: (id: string) => void;
}) {
  return (
    <Table aria-label="Denetimler">
      <TableHeader>
        <TableRow>
          {["Site", "Durum", "Kapsam", "Kalite", "Başlatan", "Oluşturulma", "Süre", "Maliyet"].map(
            (label) => (
              <TableHead key={label}>{label}</TableHead>
            ),
          )}
        </TableRow>
      </TableHeader>
      <TableBody>
        {items.map((audit) => (
          <TableRow
            key={audit.id}
            className="cursor-pointer"
            data-state={audit.id === selectedId ? "selected" : undefined}
            onClick={() => onSelect(audit.id)}
          >
            <TableCell>
              <button
                type="button"
                title={audit.target_url}
                aria-haspopup="dialog"
                className="text-primary focus-visible:ring-ring inline-block max-w-56 cursor-pointer truncate rounded-sm align-middle font-medium hover:underline focus-visible:ring-2"
              >
                {audit.target_host}
              </button>
            </TableCell>
            <TableCell>
              <StatusBadge audit={audit} />
            </TableCell>
            <TableCell>{audit.mode === "full" ? "Tam denetim" : "Hızlı özet"}</TableCell>
            <TableCell>{audit.quality === "standard" ? "Standart" : "Yüksek"}</TableCell>
            <TableCell>{audit.created_by_email ?? "-"}</TableCell>
            <TableCell>
              <time dateTime={audit.created_at}>{formatFullDate(audit.created_at)}</time>
            </TableCell>
            <TableCell className="tabular-nums">
              <AuditDuration audit={audit} />
            </TableCell>
            <TableCell className="tabular-nums">{formatAuditCost(audit.usage.cost_usd)}</TableCell>
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}

function LoadError({ children, retry }: { children: string; retry: () => void }) {
  return (
    <div className="flex flex-wrap items-center gap-2" role="alert">
      <span className="text-destructive text-sm">{children}</span>
      <Button variant="outline" size="sm" onClick={retry}>
        Yeniden dene
      </Button>
    </div>
  );
}

export function DigitalAudits() {
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const config = useDigitalAuditConfig();
  const list = useDigitalAudits();
  const items = list.data?.items ?? [];
  const hasActiveAudits = items.some((audit) => isActiveAudit(audit.status));
  const detail = useDigitalAudit(selectedId, hasActiveAudits);
  const selected = detail.data ?? items.find((audit) => audit.id === selectedId);

  return (
    <main className="mx-auto w-full max-w-7xl min-w-0 space-y-6 px-4 py-6 md:p-8">
      <header className="space-y-1">
        <h1 className="flex items-center gap-2 text-2xl font-semibold tracking-tight md:text-3xl">
          <Globe className="text-primary size-6" aria-hidden />
          Dijital Denetim
        </h1>
        <p className="text-muted-foreground text-sm">
          Bir mağaza ya da marka sitesinin dijital varlığını denetler; sonuç, müşteri görüşmesinde
          kullanılabilecek bir sunum olarak indirilir.
        </p>
      </header>

      {config.isError && (
        <LoadError retry={config.refetch}>Denetim ayarları yüklenemedi.</LoadError>
      )}
      {config.isPending && (
        <Skeleton className="h-32 w-full" aria-label="Denetim ayarları yükleniyor" />
      )}
      {config.data?.enabled && (
        <AuditForm config={config.data} onCreated={(audit) => setSelectedId(audit.id)} />
      )}
      {config.data?.enabled === false && (
        <Card>
          <CardHeader>
            <CardTitle>Denetim servisi henüz yapılandırılmadı</CardTitle>
            <CardDescription>
              Servis yapılandırıldığında buradan yeni denetim başlatabilirsiniz.
            </CardDescription>
          </CardHeader>
        </Card>
      )}

      <Card>
        <CardHeader>
          <CardTitle>
            <h2>Denetimler</h2>
          </CardTitle>
        </CardHeader>
        <CardContent className="min-w-0 space-y-2">
          {list.isError && <LoadError retry={list.refetch}>Denetimler yüklenemedi.</LoadError>}
          {list.isPending ? (
            <Skeleton className="h-20 w-full" aria-label="Denetimler yükleniyor" />
          ) : items.length ? (
            <AuditTable items={items} selectedId={selectedId} onSelect={setSelectedId} />
          ) : (
            list.isSuccess && (
              <p className="text-muted-foreground py-4 text-center">Henüz denetim yok.</p>
            )
          )}
        </CardContent>
      </Card>

      <Sheet
        open={selectedId !== null}
        onOpenChange={(open) => {
          if (!open) setSelectedId(null);
        }}
      >
        <SheetContent
          showCloseButton={false}
          className="overflow-y-auto data-[side=right]:w-full data-[side=right]:sm:max-w-xl"
        >
          <SheetHeader className="border-b pr-14">
            <SheetTitle className="break-all">
              {selected?.target_host ?? "Denetim ayrıntıları"}
            </SheetTitle>
            {selected && <StatusBadge audit={selected} />}
          </SheetHeader>
          <SheetClose
            render={
              <Button
                variant="ghost"
                size="icon-sm"
                className="absolute top-3 right-3"
                aria-label="Kapat"
              />
            }
          >
            <X aria-hidden />
          </SheetClose>
          <div className="min-w-0 space-y-3 px-4 pb-6">
            {detail.isError && (
              <LoadError retry={detail.refetch}>Denetim ayrıntıları yüklenemedi.</LoadError>
            )}
            {detail.data ? (
              <AuditDetailPanel
                key={detail.data.id}
                audit={detail.data}
                onDeleted={() =>
                  setSelectedId((current) => (current === selectedId ? null : current))
                }
              />
            ) : (
              detail.isPending && (
                <Skeleton className="h-28 w-full" aria-label="Denetim ayrıntıları yükleniyor" />
              )
            )}
          </div>
        </SheetContent>
      </Sheet>
    </main>
  );
}
