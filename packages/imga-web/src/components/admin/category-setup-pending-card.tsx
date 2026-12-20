"use client";

import { Layers, Loader2 } from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { create } from "zustand";

import { CategorySetupGateDialog } from "@/components/onboarding/category-setup-gate";
import { Button } from "@/components/ui/button";
import {
  type AwaitingTenant,
  useAdminCategorySetupPending,
} from "@/hooks/use-admin-category-setup";
import { useCategorySetup } from "@/hooks/use-onboarding";
import { useAuthStore } from "@/lib/auth-store";
import { useTranslation } from "@/lib/i18n/use-translation";
import { formatDateTr, relativeTimeTr } from "@/lib/relative-time";

// AppShell, etkin kurum değişince sayfa ağacını yeniden kurar
// (key=tenant_id). "Geçince kapıyı aç" isteği bileşen durumunda
// yaşayamaz; yeniden kurulan kart buradan okur.
const useGateRequest = create<{
  tenantId: string | null;
  request: (tenantId: string | null) => void;
}>((set) => ({
  tenantId: null,
  request: (tenantId) => set({ tenantId }),
}));

/** Uyarı şeridi yalnız etkin kurumda görünür; bu kart, verisi kategori
 *  onayı bekleyen bütün kurumları süper yöneticiye tek yerde gösterir.
 *  Karar kurumun kendi kapısından verilir: düğme o kuruma geçer ve
 *  öneri penceresini açar. */
export function CategorySetupPendingCard() {
  const { t } = useTranslation();
  const pending = useAdminCategorySetupPending();
  const activeTenantId = useAuthStore((s) => s.activeContext?.tenant_id ?? null);
  const switchTenant = useAuthStore((s) => s.switchTenant);
  const [switchingId, setSwitchingId] = useState<string | null>(null);
  const requestedTenantId = useGateRequest((s) => s.tenantId);
  const requestGate = useGateRequest((s) => s.request);
  // Liste 60 sn bayat olabilir; kapı (ve ücretli öneri) yalnız etkin
  // kurumun verisi gerçekten bekliyorsa açılır, şeritle aynı koşul.
  const setup = useCategorySetup();
  const gateOpen =
    requestedTenantId !== null &&
    requestedTenantId === activeTenantId &&
    setup.data?.status === "pending" &&
    setup.data.pending_batches.length > 0;

  const rows = pending.data ?? [];
  const waiting = rows.filter((row) => row.waiting_batches > 0);
  const idle = rows.filter((row) => row.waiting_batches === 0);

  async function review(row: AwaitingTenant) {
    setSwitchingId(row.tenant_id);
    try {
      requestGate(row.tenant_id);
      if (row.tenant_id !== activeTenantId) {
        await switchTenant(row.tenant_id);
        toast.success(t("admin.categorySetup.switched", { name: row.name }));
      }
    } catch {
      requestGate(null);
      toast.error(t("shell.tenant.switchFailed"));
    } finally {
      setSwitchingId(null);
    }
  }

  return (
    <>
      {rows.length > 0 && (
        <section
          aria-label={t("admin.categorySetup.title")}
          className="space-y-3 rounded-2xl border border-amber-200 bg-amber-50 p-4 dark:border-amber-900/50 dark:bg-amber-950/30"
        >
          <div className="flex items-start gap-3">
            <Layers className="mt-0.5 size-5 shrink-0 text-amber-600" aria-hidden />
            <div className="space-y-0.5 text-sm text-amber-900 dark:text-amber-100">
              <h2 className="font-medium">{t("admin.categorySetup.title")}</h2>
              <p>
                {waiting.length > 0
                  ? t("admin.categorySetup.desc")
                  : t("admin.categorySetup.noneWaiting")}
              </p>
            </div>
          </div>

          {waiting.length > 0 && (
            <ul className="divide-y divide-amber-200/70 rounded-xl border border-amber-200/70 bg-white/70 dark:divide-amber-900/40 dark:border-amber-900/40 dark:bg-transparent">
              {waiting.map((row) => (
                <li
                  key={row.tenant_id}
                  className="flex flex-col gap-2 p-3 sm:flex-row sm:items-center sm:justify-between"
                >
                  <div className="min-w-0 space-y-0.5">
                    <p className="truncate text-sm font-medium">
                      <span>{row.name}</span>{" "}
                      <span className="text-muted-foreground font-mono text-xs font-normal">
                        {row.slug}
                      </span>
                    </p>
                    <p className="text-muted-foreground text-xs">
                      {t("admin.categorySetup.waitingData", {
                        rows: row.waiting_rows.toLocaleString("tr-TR"),
                        batches: row.waiting_batches.toLocaleString("tr-TR"),
                      })}
                      {row.waiting_since ? (
                        <span title={formatDateTr(row.waiting_since)}>
                          {" · "}
                          {t("admin.categorySetup.waitingSince", {
                            when: relativeTimeTr(row.waiting_since),
                          })}
                        </span>
                      ) : null}
                    </p>
                  </div>
                  <Button
                    size="sm"
                    onClick={() => review(row)}
                    disabled={switchingId !== null}
                    className="shrink-0 gap-1.5"
                  >
                    {switchingId === row.tenant_id ? (
                      <Loader2 className="size-3.5 animate-spin" aria-hidden />
                    ) : null}
                    {row.tenant_id === activeTenantId
                      ? t("admin.categorySetup.reviewActive")
                      : t("admin.categorySetup.review")}
                  </Button>
                </li>
              ))}
            </ul>
          )}

          {idle.length > 0 && (
            <p className="text-xs text-amber-900/80 dark:text-amber-100/80">
              {t("admin.categorySetup.idle", {
                names: idle.map((row) => row.name).join(", "),
              })}
            </p>
          )}
        </section>
      )}
      <CategorySetupGateDialog open={gateOpen} onClose={() => requestGate(null)} />
    </>
  );
}
