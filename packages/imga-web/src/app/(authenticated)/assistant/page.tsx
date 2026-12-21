"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { Suspense, useEffect, useRef } from "react";

import {
  AssistantClear,
  AssistantExamples,
  AssistantInput,
  AssistantMessages,
  useAssistantSubmit,
} from "@/components/assistant-conversation";
import { Loading, Workspace } from "@/components/intelligence/fields";
import { onAssistantScopeChange, useAssistantStore } from "@/lib/assistant-store";
import { useTranslation } from "@/lib/i18n/use-translation";

export default function Page() {
  return (
    <Suspense fallback={<Loading />}>
      <AssistantPage />
    </Suspense>
  );
}

function AssistantPage() {
  const { t } = useTranslation();
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const autoAsked = useRef(false);
  const submit = useAssistantSubmit((question) => {
    autoAsked.current = true;
    const next = new URLSearchParams(params.toString());
    next.set("q", question);
    router.replace(`${pathname}?${next.toString()}`, { scroll: false });
  });

  useEffect(
    () =>
      onAssistantScopeChange(() => {
        // AppShell remounts the page on a Kurum switch. Remove the previous
        // question before that mount can submit it under the new identity.
        const url = new URL(window.location.href);
        if (url.pathname !== pathname || !url.searchParams.has("q")) return;
        url.searchParams.delete("q");
        window.history.replaceState(null, "", url);
      }),
    [pathname],
  );

  const initialQuestion = params.get("q");
  useEffect(() => {
    if (autoAsked.current || !initialQuestion) return;
    if (new URLSearchParams(window.location.search).get("q") !== initialQuestion) return;
    autoAsked.current = true;
    const { messages } = useAssistantStore.getState();
    if (!messages.some((m) => m.role === "user" && m.content === initialQuestion)) {
      void submit(initialQuestion);
    }
  }, [initialQuestion, submit]);

  return (
    <Workspace
      title={t("assistant.title")}
      actions={<AssistantClear onClear={() => router.replace(pathname, { scroll: false })} />}
    >
      <AssistantExamples inputRef={inputRef} submit={submit} />
      <AssistantMessages submit={submit} />
      <AssistantInput inputRef={inputRef} submit={submit} />
    </Workspace>
  );
}
