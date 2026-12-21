"use client";

import { Bot, Maximize2, X } from "lucide-react";
import Link from "next/link";
import { useRef } from "react";

import {
  AssistantClear,
  AssistantExamples,
  AssistantInput,
  AssistantMessages,
  useAssistantSubmit,
} from "@/components/assistant-conversation";
import { Button } from "@/components/ui/button";
import {
  Sheet,
  SheetClose,
  SheetContent,
  SheetHeader,
  SheetTitle,
  SheetTrigger,
} from "@/components/ui/sheet";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { useRoleFlags } from "@/hooks/use-role-flags";
import { useTranslation } from "@/lib/i18n/use-translation";

export function AssistantPanel() {
  const { role, isSuperAdmin } = useRoleFlags();
  const { t } = useTranslation();
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const submit = useAssistantSubmit();
  if (!role && !isSuperAdmin) return null;

  return (
    <Sheet>
      <Tooltip>
        <TooltipTrigger
          render={
            <SheetTrigger
              aria-label={t("assistant.openPanel")}
              className="bg-background text-primary shadow-pop hover:bg-accent focus-visible:ring-ring inline-flex size-14 items-center justify-center rounded-full border transition-colors focus-visible:ring-2 focus-visible:ring-offset-2 focus-visible:outline-none"
            >
              <Bot className="size-6" aria-hidden />
            </SheetTrigger>
          }
        />
        <TooltipContent side="left" sideOffset={10} className="hidden md:inline-flex">
          {t("assistant.openPanel")}
        </TooltipContent>
      </Tooltip>
      <SheetContent
        side="right"
        initialFocus={inputRef}
        showCloseButton={false}
        className="bg-background gap-0 data-[side=right]:w-full data-[side=right]:sm:max-w-xl"
      >
        <SheetHeader className="gap-3 border-b sm:px-6">
          <div className="flex items-center justify-between gap-2">
            <SheetTitle className="flex items-center gap-2 text-lg font-semibold">
              <Bot className="text-primary size-5" aria-hidden />
              {t("assistant.title")}
            </SheetTitle>
            <SheetClose
              aria-label={t("assistant.closePanel")}
              render={<Button variant="ghost" size="icon" />}
            >
              <X aria-hidden />
            </SheetClose>
          </div>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <Link
              href="/assistant"
              className="text-primary inline-flex items-center gap-1.5 text-sm font-medium underline-offset-4 hover:underline"
            >
              <Maximize2 className="size-4" aria-hidden />
              {t("assistant.openPage")}
            </Link>
            <AssistantClear />
          </div>
        </SheetHeader>
        <div className="min-h-0 flex-1 space-y-5 overflow-y-auto overscroll-contain p-4 [overflow-wrap:anywhere] sm:p-6">
          <AssistantExamples inputRef={inputRef} submit={submit} />
          <AssistantMessages submit={submit} />
        </div>
        <div className="shrink-0 px-4 pb-4 sm:px-6 [&_textarea]:max-h-[30dvh]">
          <AssistantInput inputRef={inputRef} submit={submit} focusWhileBusy />
        </div>
      </SheetContent>
    </Sheet>
  );
}
