"use client";

import { ChevronDown } from "lucide-react";

import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { useCategories } from "@/hooks/use-categories";
import { useTranslation } from "@/lib/i18n/use-translation";

export function CategoryFilterDropdown({
  selected,
  onApply,
}: {
  selected: string[];
  onApply: (codes: string[]) => void;
}) {
  const { t, locale } = useTranslation();
  const categories = useCategories();

  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        render={
          <Button variant="outline" size="sm" className="gap-1">
            {t("reviews.categoryFilter.trigger")}
            {selected.length > 0 && ` (${selected.length})`}
            <ChevronDown className="size-4" aria-hidden />
          </Button>
        }
      />
      <DropdownMenuContent align="start" className="max-h-80 w-64 overflow-y-auto">
        {categories.data
          ?.filter((c) => c.is_enabled && !c.is_archived)
          .map(({ code, label_tr, label_en }) => (
            <DropdownMenuCheckboxItem
              key={code}
              checked={selected.includes(code)}
              onCheckedChange={(checked) =>
                onApply(checked ? [...selected, code] : selected.filter((c) => c !== code))
              }
            >
              {locale === "en" ? label_en || label_tr : label_tr}
            </DropdownMenuCheckboxItem>
          ))}
        {selected.length > 0 && (
          <>
            <DropdownMenuSeparator />
            <DropdownMenuItem onClick={() => onApply([])} className="text-muted-foreground text-xs">
              {t("reviews.perspFilter.clearAll")}
            </DropdownMenuItem>
          </>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
