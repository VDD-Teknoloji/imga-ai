import { useEffect, useState } from "react";

import { isActiveAudit, type AuditSummary } from "@/hooks/use-digital-audits";

const costFormat = new Intl.NumberFormat("tr-TR", {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});

export function formatAuditCost(cost: number): string {
  return cost === 0 ? "-" : `${costFormat.format(cost)} USD`;
}

export function formatAuditDuration(audit: AuditSummary, now: number): string {
  const start = Date.parse(audit.started_at ?? audit.created_at);
  const end = isActiveAudit(audit.status) ? now : Date.parse(audit.finished_at ?? "");
  if (!Number.isFinite(end - start)) return "-";
  const seconds = Math.max(0, Math.floor((end - start) / 1000));
  const minutes = Math.floor(seconds / 60);
  return minutes ? `${minutes} dk ${seconds % 60} sn` : `${seconds} sn`;
}

export function useAuditClock(active: boolean): number {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    if (!active) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [active]);
  return now;
}
