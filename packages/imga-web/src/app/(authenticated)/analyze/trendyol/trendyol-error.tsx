import { trendyolErrorCode } from "@/hooks/use-trendyol-import";
import { useTranslation } from "@/lib/i18n/use-translation";

export function TrendyolError({ error }: { error: unknown }) {
  const { t } = useTranslation();
  const code = trendyolErrorCode(error) ?? "unknown";
  return (
    <p role="alert" className="text-destructive text-sm">
      {t(`analyze.trendyol.error.${code}`)}
    </p>
  );
}
