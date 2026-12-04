"use client";

import { useState, type FormEvent } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { useRoleFlags } from "@/hooks/use-role-flags";
import {
  useDeleteTrendyolConnection,
  useSaveTrendyolConnection,
  type TrendyolConnection,
} from "@/hooks/use-trendyol-import";
import { useTranslation } from "@/lib/i18n/use-translation";

import { TrendyolError } from "./trendyol-error";

function CredentialForm({
  sellerId,
  daily,
  onSaved,
  onCancel,
}: {
  sellerId: string | null;
  daily: boolean;
  onSaved?: () => void;
  onCancel?: () => void;
}) {
  const { t } = useTranslation();
  const save = useSaveTrendyolConnection();
  const [draftDaily, setDraftDaily] = useState(daily);

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const fields = new FormData(form);
    const seller = sellerId ?? String(fields.get("seller_id") ?? "").trim();
    if (!seller || save.isPending) return;
    save.mutate(
      {
        seller_id: seller,
        api_key: String(fields.get("api_key") ?? "").trim(),
        api_secret: String(fields.get("api_secret") ?? "").trim(),
        sync_interval_minutes: draftDaily ? 1440 : null,
      },
      {
        onSuccess: () => {
          form.reset();
          save.reset();
          onSaved?.();
        },
      },
    );
  }

  return (
    <form method="post" onSubmit={submit} autoComplete="off" className="space-y-4">
      {sellerId ? (
        <p className="text-muted-foreground text-sm">{t("analyze.trendyol.confirmSchedule")}</p>
      ) : (
        <div className="space-y-1.5">
          <Label htmlFor="trendyol-seller">{t("analyze.trendyol.seller")}</Label>
          <Input
            id="trendyol-seller"
            name="seller_id"
            required
            inputMode="numeric"
            pattern="[0-9]+"
            maxLength={32}
          />
        </div>
      )}
      <div className="grid gap-4 sm:grid-cols-2">
        <div className="space-y-1.5">
          <Label htmlFor="trendyol-key">{t("analyze.trendyol.key")}</Label>
          <Input
            id="trendyol-key"
            name="api_key"
            type="password"
            autoComplete="off"
            required
            maxLength={4096}
          />
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="trendyol-secret">{t("analyze.trendyol.secret")}</Label>
          <Input
            id="trendyol-secret"
            name="api_secret"
            type="password"
            autoComplete="off"
            required
            maxLength={4096}
          />
        </div>
      </div>
      {!sellerId && (
        <div className="flex items-center gap-2">
          <Switch id="trendyol-daily" checked={draftDaily} onCheckedChange={setDraftDaily} />
          <Label htmlFor="trendyol-daily">{t("analyze.trendyol.daily")}</Label>
        </div>
      )}
      {save.isError && <TrendyolError error={save.error} />}
      <div className="flex flex-wrap gap-2">
        <Button type="submit" disabled={save.isPending}>
          {t(
            save.isPending
              ? "analyze.trendyol.saving"
              : sellerId
                ? "analyze.trendyol.saveChange"
                : "analyze.trendyol.save",
          )}
        </Button>
        {onCancel && (
          <Button type="button" variant="outline" disabled={save.isPending} onClick={onCancel}>
            {t("analyze.trendyol.cancel")}
          </Button>
        )}
      </div>
    </form>
  );
}

function ConnectedAdmin({ connection }: { connection: TrendyolConnection }) {
  const { t } = useTranslation();
  const remove = useDeleteTrendyolConnection();
  const [edit, setEdit] = useState<"enableDaily" | "disableDaily" | "remove" | null>(null);
  const daily = connection.sync_interval_minutes === 1440;
  const editingSchedule = edit === "enableDaily" || edit === "disableDaily";

  return (
    <div className="space-y-4">
      <div className="flex items-center gap-2">
        <Switch
          id="trendyol-daily"
          checked={editingSchedule ? edit === "enableDaily" : daily}
          disabled={edit !== null || !connection.seller_id}
          onCheckedChange={(checked) => setEdit(checked ? "enableDaily" : "disableDaily")}
        />
        <Label htmlFor="trendyol-daily">{t("analyze.trendyol.daily")}</Label>
      </div>
      {editingSchedule && (
        <CredentialForm
          sellerId={connection.seller_id}
          daily={edit === "enableDaily"}
          onSaved={() => setEdit(null)}
          onCancel={() => setEdit(null)}
        />
      )}
      {edit === "remove" && (
        <div className="space-y-2">
          <p>{t("analyze.trendyol.removeConfirm")}</p>
          <div className="flex flex-wrap gap-2">
            <Button
              variant="destructive"
              disabled={remove.isPending}
              onClick={() => remove.mutate()}
            >
              {t("analyze.trendyol.confirmRemove")}
            </Button>
            <Button variant="outline" disabled={remove.isPending} onClick={() => setEdit(null)}>
              {t("analyze.trendyol.cancel")}
            </Button>
          </div>
          {remove.isError && <TrendyolError error={remove.error} />}
        </div>
      )}
      {edit === null && (
        <Button variant="outline" onClick={() => setEdit("remove")}>
          {t("analyze.trendyol.remove")}
        </Button>
      )}
    </div>
  );
}

export function ConnectionCard({ connection }: { connection: TrendyolConnection }) {
  const { t } = useTranslation();
  const { isAdmin } = useRoleFlags();
  return (
    <Card>
      <CardHeader>
        <CardTitle>
          <h2>{t("analyze.trendyol.connection")}</h2>
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-4">
        {connection.connected ? (
          <>
            <div className="flex flex-wrap items-center gap-2" role="status">
              <Badge>{t("analyze.trendyol.connected")}</Badge>
              <span className="min-w-0 break-all">
                {t("analyze.trendyol.sellerWithId", { id: connection.seller_id ?? "—" })}
              </span>
            </div>
            {isAdmin && <ConnectedAdmin key={connection.seller_id} connection={connection} />}
          </>
        ) : (
          <>
            <p className="text-muted-foreground">
              {t(isAdmin ? "analyze.trendyol.connectHelp" : "analyze.trendyol.askAdmin")}
            </p>
            {isAdmin && <CredentialForm sellerId={null} daily={false} />}
          </>
        )}
      </CardContent>
    </Card>
  );
}
