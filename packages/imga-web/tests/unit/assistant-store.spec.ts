import { expect, test } from "@playwright/test";

import type { AssistantAnswer } from "@/hooks/use-assistant";
import { useAssistantStore } from "@/lib/assistant-store";
import { useAuthStore } from "@/lib/auth-store";
import type { ActiveContext, UserSummary } from "@/lib/types";

const user: UserSummary = {
  id: "user-1",
  email: "user@example.invalid",
  full_name: "Deniz",
  is_super_admin: true,
};
const activeContext: ActiveContext = {
  tenant_id: "kurum-1",
  tenant_name: "Örnek Kurum",
  tenant_slug: "ornek",
  role: "tenant_admin",
  language: "tr",
};

const answer: AssistantAnswer = {
  answer: "Teslimat için 8 olumsuz yorum var.",
  evidence: {
    kind: "category_sentiment",
    rows: [
      {
        code: "kargo",
        label: "Teslimat",
        positive: 2,
        neutral: 0,
        negative: 8,
        negative_share: 80,
      },
    ],
  },
  scope: {
    period_label: "Son 30 gün",
    current: { from: "2026-11-20", to: "2026-12-19" },
    previous: { from: "2026-10-21", to: "2026-11-19" },
    window_days: 30,
    focus_category: null,
    focus_category_label: null,
    focus_stage: null,
    focus_stage_label: null,
    focus_sentiment: null,
  },
  highlights: [],
  follow_ups: [],
  data_gaps: [],
  llm_used: false,
  model: null,
  provider: null,
  warnings: [],
};

const chat = useAssistantStore.getState;
const realFetch = globalThis.fetch;

test.beforeEach(() => {
  useAuthStore.setState({ user, activeContext });
});

test.afterEach(() => {
  globalThis.fetch = realFetch;
  useAuthStore.setState(useAuthStore.getInitialState());
  chat().clear();
});

test("panel ve sayfa aynı taslağı, bekleyen soruyu ve yanıt geçmişini kullanır", () => {
  const panel = chat();
  panel.setDraft(" Teslimat nasıl? ");
  const page = chat();
  const request = page.begin(page.draft)!;
  expect(request).toMatchObject({ question: "Teslimat nasıl?", history: [] });
  expect(chat()).toMatchObject({ draft: "", busy: true });
  expect(panel.begin("İkinci soru")).toBeNull();

  useAuthStore.setState({ user: { ...user }, activeContext: { ...activeContext } });
  panel.finish(request.signal, answer);
  expect(chat().busy).toBe(false);
  expect(chat().messages[1]?.answer).toEqual(answer);
  const next = page.begin("Önceki ay?")!;
  expect(next.history).toEqual([
    { role: "user", content: request.question },
    { role: "assistant", content: answer.answer },
  ]);
  page.finish(next.signal, "Yanıt alınamadı.");
  expect(chat().messages.at(-1)?.error).toBe(true);
  expect(panel.begin("Tekrar dene")?.history).toEqual([
    ...next.history,
    { role: "user", content: next.question },
  ]);
  page.clear();
  expect(chat()).toMatchObject({ messages: [], draft: "", busy: false });
});

for (const change of ["Kurum", "kullanıcı", "çıkış", "oturum sonu"]) {
  test(`Sohbet sıfırlanır, geciken yanıt yeni sohbete yazılmaz (${change})`, async () => {
    const first = chat().begin("İlk soru")!;
    chat().finish(first.signal, answer);
    const pending = chat().begin("Eski soru")!;
    chat().setDraft("Özel taslak");

    if (change === "Kurum") {
      useAuthStore.setState({ activeContext: { ...activeContext, tenant_id: "kurum-2" } });
    } else if (change === "kullanıcı") {
      useAuthStore.setState({ user: { ...user, id: "user-2" } });
    } else if (change === "çıkış") {
      globalThis.fetch = async () => new Response(null, { status: 204 });
      await useAuthStore.getState().logout();
    } else {
      useAuthStore.getState().handleSessionExpired();
    }

    expect(chat()).toMatchObject({ messages: [], draft: "", busy: false });
    expect(pending.signal.aborted).toBe(true);
    useAuthStore.setState({ user, activeContext });
    const next = chat().begin("Yeni soru")!;
    expect(next.history).toEqual([]);
    chat().finish(pending.signal, answer);
    expect(chat()).toMatchObject({ busy: true, messages: [{ content: next.question }] });
  });
}
