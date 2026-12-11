import { useEffect, useMemo, useRef, useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { Download } from "lucide-react";
import { toast } from "sonner";

import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogTrigger,
} from "@/components/ui/alert-dialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  digitalAuditErrorCode,
  downloadAuditArtifact,
  isActiveAudit,
  useCancelDigitalAudit,
  useDeleteDigitalAudit,
  type AuditArtifact,
  type AuditDetail,
} from "@/hooks/use-digital-audits";
import { formatAuditCost, formatAuditDuration, useAuditClock } from "./audit-format";

const failureMessages = new Map([
  ["timeout", "Süre sınırı aşıldı."],
  ["budget_exceeded", "Harcama üst sınırı aşıldı."],
  ["agent_failed", "Denetim tamamlanamadı."],
  ["no_output", "Denetim bitti ancak sunum üretilmedi."],
  ["runner_restarted", "Denetim servisi yeniden başlatıldı; denetim yarıda kaldı."],
  ["runner_lost", "Denetim servisi bu işi kaybetti."],
  ["runner_rejected", "Denetim servisi isteği reddetti."],
  ["skill_missing", "Denetim yönergeleri sunucuda bulunamadı."],
  ["llm_key_missing", "Yapay zekâ anahtarı tanımlı değil."],
]);
const activityLabels = { text: "Not", tool: "İşlem", error: "Hata" };
const artifactLabels = {
  deck: "Sunumu indir (HTML)",
  evidence: "Kanıt defterini indir",
  brief: "Görüşme brifini indir",
};
const sizeNumber = new Intl.NumberFormat("tr-TR", { maximumFractionDigits: 1 });

function formatSize(bytes: number) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 ** 2) return `${sizeNumber.format(bytes / 1024)} KB`;
  return `${sizeNumber.format(bytes / 1024 ** 2)} MB`;
}

function ActivityLog({ activity }: { activity: AuditDetail["activity"] }) {
  const log = useRef<HTMLDivElement>(null);
  const followLatest = useRef(true);
  const entries = useMemo(
    () => [...activity].sort((a, b) => Date.parse(a.at) - Date.parse(b.at)),
    [activity],
  );
  useEffect(() => {
    if (followLatest.current && log.current) log.current.scrollTop = log.current.scrollHeight;
  }, [activity]);

  return (
    <div className="space-y-2">
      <h3 className="font-medium">Etkinlik günlüğü</h3>
      <div
        ref={log}
        role="log"
        aria-label="Etkinlik günlüğü"
        tabIndex={0}
        className="max-h-72 space-y-2 overflow-y-auto rounded-lg border p-3 [overflow-anchor:none]"
        onScroll={({ currentTarget }) => {
          followLatest.current =
            currentTarget.scrollHeight - currentTarget.scrollTop - currentTarget.clientHeight <= 1;
        }}
      >
        {activity.length === 0 && <p className="text-muted-foreground">Henüz etkinlik yok.</p>}
        {entries.map((entry, index) => (
          <div key={`${entry.at}-${index}`} className="flex items-start gap-2">
            <Badge variant={entry.kind === "error" ? "destructive" : "outline"}>
              {activityLabels[entry.kind]}
            </Badge>
            <span className="min-w-0 wrap-anywhere whitespace-pre-wrap">{entry.text}</span>
          </div>
        ))}
      </div>
    </div>
  );
}

function ArtifactDownload({ id, artifact }: { id: string; artifact: AuditArtifact }) {
  const { mutate, isPending } = useMutation({
    mutationFn: () => downloadAuditArtifact(id, artifact),
    onError: () => toast.error("Dosya indirilemedi. Yeniden deneyin."),
  });
  return (
    <div className="space-y-1">
      <Button
        type="button"
        variant="outline"
        className="h-auto max-w-full flex-wrap justify-start py-1.5 whitespace-normal"
        disabled={isPending}
        onClick={() => mutate()}
      >
        <Download aria-hidden />
        {artifactLabels[artifact.kind]}
        <span className="text-muted-foreground text-xs font-normal">
          ({formatSize(artifact.size)})
        </span>
      </Button>
      {artifact.kind === "deck" && (
        <p className="text-muted-foreground text-xs">
          Sunum indirilen dosyadan açılır; ok tuşlarıyla gezilir, yazdır ile PDF alınır.
        </p>
      )}
    </div>
  );
}

function AuditAction({ audit, onDeleted }: { audit: AuditDetail; onDeleted: () => void }) {
  const [open, setOpen] = useState(false);
  const cancel = useCancelDigitalAudit();
  const remove = useDeleteDigitalAudit();
  const active = isActiveAudit(audit.status);
  const actionLabel = active ? "İptal et" : "Sil";
  const disabled = cancel.isPending || remove.isPending || (active && audit.cancel_requested);

  async function confirm() {
    try {
      if (active) {
        await cancel.mutateAsync(audit.id);
        toast.success("İptal isteği gönderildi.");
      } else {
        await remove.mutateAsync(audit.id);
        toast.success("Denetim silindi.");
        onDeleted();
      }
      setOpen(false);
    } catch (error) {
      if (digitalAuditErrorCode(error) === "audit_active") {
        toast.error("Sıradaki veya çalışan denetim silinemez.");
      } else {
        toast.error(active ? "İptal isteği gönderilemedi." : "Denetim silinemedi.");
      }
    }
  }

  return (
    <AlertDialog open={open} onOpenChange={setOpen}>
      <AlertDialogTrigger disabled={disabled} render={<Button variant="destructive" />}>
        {actionLabel}
      </AlertDialogTrigger>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>
            {active ? "Denetim iptal edilsin mi?" : "Denetim silinsin mi?"}
          </AlertDialogTitle>
          <AlertDialogDescription>
            {active ? "Denetim durdurulacak." : "Denetim ve dosyaları kalıcı olarak silinir."}
          </AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel>Vazgeç</AlertDialogCancel>
          <AlertDialogAction disabled={disabled} onClick={confirm}>
            {actionLabel}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}

export function AuditDetailPanel({
  audit,
  onDeleted,
}: {
  audit: AuditDetail;
  onDeleted: () => void;
}) {
  const active = isActiveAudit(audit.status);
  const now = useAuditClock(active);
  return (
    <section aria-label="Denetim ayrıntıları" className="min-w-0 space-y-4">
      {active ? (
        <>
          <dl className="flex flex-wrap gap-x-8 gap-y-2">
            <div className="min-w-0">
              <dt className="text-muted-foreground text-xs">Aşama</dt>
              <dd className="wrap-anywhere">{audit.phase || "Hazırlanıyor"}</dd>
            </div>
            <div>
              <dt className="text-muted-foreground text-xs">Geçen süre</dt>
              <dd className="tabular-nums">{formatAuditDuration(audit, now)}</dd>
            </div>
          </dl>
          <ActivityLog key={audit.id} activity={audit.activity} />
        </>
      ) : (
        <>
          {audit.status === "failed" && (
            <div className="space-y-2">
              <p className="text-destructive">
                {failureMessages.get(audit.error_code ?? "") ??
                  "Denetim sırasında bir hata oluştu."}
              </p>
              {audit.error_message && (
                <details>
                  <summary className="w-fit cursor-pointer text-sm">Teknik ayrıntı</summary>
                  <p className="text-muted-foreground mt-1 wrap-anywhere whitespace-pre-wrap">
                    {audit.error_message}
                  </p>
                </details>
              )}
            </div>
          )}
          {audit.summary && <p className="wrap-anywhere whitespace-pre-wrap">{audit.summary}</p>}
          <p className="text-muted-foreground">
            {audit.usage.turns} tur · {formatAuditCost(audit.usage.cost_usd)}
          </p>
          {audit.artifacts.map((artifact) => (
            <ArtifactDownload
              key={`${audit.id}-${artifact.name}`}
              id={audit.id}
              artifact={artifact}
            />
          ))}
        </>
      )}
      <AuditAction key={`${audit.id}-${active}`} audit={audit} onDeleted={onDeleted} />
    </section>
  );
}
