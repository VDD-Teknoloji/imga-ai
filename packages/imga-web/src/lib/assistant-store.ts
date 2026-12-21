import { create } from "zustand";

import type { AssistantAnswer, AssistantRequest, AssistantTurn } from "@/hooks/use-assistant";
import { useAuthStore } from "@/lib/auth-store";

export interface Message extends AssistantTurn {
  id: number;
  answer?: AssistantAnswer;
  error?: boolean;
}

interface AssistantState {
  messages: Message[];
  draft: string;
  busy: boolean;
  setDraft: (draft: string) => void;
  begin: (question: string) => AssistantRequest | null;
  finish: (signal: AbortSignal, result: AssistantAnswer | string) => void;
  clear: () => void;
}

// Yanıtlar müşteri alıntıları içerir. Yalnızca bu sekmenin belleğinde tut.
export const useAssistantStore = create<AssistantState>((set, get) => {
  let pending: AbortController | null = null;
  return {
    messages: [],
    draft: "",
    busy: false,
    setDraft: (draft) => set({ draft }),
    begin: (input) => {
      const question = input.trim();
      if (!question || pending) return null;
      const { messages } = get();
      const history = messages
        .filter((message) => !message.error)
        .map(({ role, content }) => ({ role, content }));
      pending = new AbortController();
      const { signal } = pending;
      set({
        messages: [...messages, { id: messages.length, role: "user", content: question }],
        draft: "",
        busy: true,
      });
      return { question, history, signal };
    },
    finish: (signal, result) => {
      // Eski isteğin yanıtı veya hatası yeni sohbeti etkilemesin.
      if (signal !== pending?.signal) return;
      pending = null;
      const { messages } = get();
      const reply =
        typeof result === "string"
          ? { content: result, error: true }
          : { content: result.answer, answer: result };
      set({
        messages: [...messages, { id: messages.length, role: "assistant", ...reply }],
        busy: false,
      });
    },
    clear: () => {
      pending?.abort();
      pending = null;
      set({ messages: [], draft: "", busy: false });
    },
  };
});

// Panel kapalıyken de çıkış, oturum sonu ve yetki değişikliklerini izle.
export function onAssistantScopeChange(reset: () => void) {
  return useAuthStore.subscribe((next, prev) => {
    if (
      next.user?.id !== prev.user?.id ||
      next.activeContext?.tenant_id !== prev.activeContext?.tenant_id ||
      next.user?.is_super_admin !== prev.user?.is_super_admin ||
      next.activeContext?.role !== prev.activeContext?.role
    ) {
      reset();
    }
  });
}

onAssistantScopeChange(() => useAssistantStore.getState().clear());
