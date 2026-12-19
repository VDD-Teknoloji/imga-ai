import { Loader2 } from "lucide-react";
import { useRef } from "react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import type { useProfileDraft } from "@/hooks/use-profile-draft";
import { useTranslation } from "@/lib/i18n/use-translation";

export const DESCRIPTION_MAX = 500;

interface Props {
  id: string;
  value: string;
  onChange: (value: string) => void;
  draft: ReturnType<typeof useProfileDraft>;
  saving: boolean;
  rows: number;
}

export function BusinessDescriptionField({ id, value, onChange, draft, saving, rows }: Props) {
  const { t } = useTranslation();
  const field = useRef<HTMLTextAreaElement>(null);
  const websiteId = `${id}-website`;

  function applyDraft(text: string) {
    // The operator can keep typing while the search is running.
    if (!field.current) return false;
    if (field.current.value.trim() && !window.confirm(t("settings.profile.draft.replace"))) {
      return false;
    }
    onChange(text);
    return true;
  }

  return (
    <div className="space-y-2">
      <Label htmlFor={websiteId}>
        {t("settings.profile.draft.website")} {t("settings.common.optional")}
      </Label>
      <Input
        id={websiteId}
        inputMode="url"
        autoComplete="off"
        maxLength={2048}
        value={draft.website}
        onChange={(event) => draft.setWebsite(event.target.value)}
        aria-describedby={`${websiteId}-help`}
      />
      <p id={`${websiteId}-help`} className="text-muted-foreground text-xs">
        {t("settings.profile.draft.websiteHelp")}
      </p>
      <div className="flex flex-wrap items-center justify-between gap-2 pt-2">
        <Label htmlFor={id}>{t("settings.profile.businessDescription")}</Label>
        <Button
          type="button"
          size="sm"
          variant="outline"
          disabled={!draft.enabled || draft.pending || saving}
          onClick={() => draft.generate(applyDraft)}
          aria-busy={draft.pending}
        >
          {draft.pending && <Loader2 className="size-4 animate-spin" aria-hidden />}
          {draft.pending ? t("settings.profile.draft.pending") : t("settings.profile.draft.action")}
        </Button>
      </div>
      <Textarea
        ref={field}
        id={id}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        maxLength={DESCRIPTION_MAX}
        rows={rows}
        placeholder={t("settings.profile.businessDescriptionPlaceholder")}
        aria-invalid={value.length > DESCRIPTION_MAX || undefined}
      />
      <p className="text-muted-foreground text-xs tabular-nums">
        {value.length} / {DESCRIPTION_MAX}
      </p>
      {draft.sources.length > 0 && (
        <p className="text-muted-foreground text-xs wrap-anywhere">
          {t("settings.profile.draft.sources")}{" "}
          {draft.sources.map(({ title, url }, i) => (
            <span key={url}>
              {i > 0 && ", "}
              <a
                href={url}
                target="_blank"
                rel="noopener noreferrer"
                className="text-primary underline"
              >
                {title}
              </a>
            </span>
          ))}
        </p>
      )}
      {draft.notFound && (
        <p role="status" className="text-muted-foreground text-sm">
          {t("settings.profile.draft.notFound")}
        </p>
      )}
      {draft.error && (
        <p role="alert" className="text-destructive text-sm">
          {draft.error}
        </p>
      )}
    </div>
  );
}
