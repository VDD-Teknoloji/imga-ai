"use client";

import { useState } from "react";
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
import { Button } from "@/components/ui/button";
import { useMarkCustomerReview } from "@/hooks/use-reviews";
import { useTranslation } from "@/lib/i18n/use-translation";

export function MarkCustomerButton({ reviewId }: { reviewId: string }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const markCustomer = useMarkCustomerReview();

  async function confirm() {
    try {
      await markCustomer.mutateAsync(reviewId);
      setOpen(false);
      toast.success(t("reviews.markCustomer.success"));
    } catch {
      toast.error(t("reviews.markCustomer.failed"));
    }
  }

  return (
    <AlertDialog open={open} onOpenChange={setOpen}>
      <AlertDialogTrigger
        render={<Button className="relative" size="sm" variant="outline" />}
        disabled={markCustomer.isPending}
      >
        {t("reviews.markCustomer.action")}
      </AlertDialogTrigger>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{t("reviews.markCustomer.action")}</AlertDialogTitle>
          <AlertDialogDescription>{t("reviews.markCustomer.confirm")}</AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel disabled={markCustomer.isPending}>
            {t("common.cancel")}
          </AlertDialogCancel>
          <AlertDialogAction variant="default" disabled={markCustomer.isPending} onClick={confirm}>
            {t("reviews.markCustomer.action")}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
