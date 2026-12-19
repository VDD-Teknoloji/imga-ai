import { expect, test } from "@playwright/test";

import { profileDraftErrorKey, profileDraftRequest } from "@/hooks/use-profile-draft";
import { settings } from "@/lib/i18n/dictionaries/settings";

test("draft requests trim lookup hints and use the saved Kurum for an existing profile", () => {
  expect(profileDraftRequest(" site.test ", { name: " Örnek ", industry: " Tekstil " })).toEqual({
    path: "/admin/tenants/profile-draft",
    body: { name: "Örnek", industry: "Tekstil", website: "site.test" },
  });
  expect(profileDraftRequest(" ", { name: "Örnek", industry: "" }).body).toEqual({ name: "Örnek" });
  expect(profileDraftRequest(" site.test ")).toEqual({
    path: "/tenants/me/profile/draft",
    body: { website: "site.test" },
  });
  expect(profileDraftRequest(" ").body).toEqual({});
});

test("each drafting error has a distinct message in both languages", () => {
  const keys = [412, 402, 429, 504, 502].map(profileDraftErrorKey);
  expect(keys).toEqual(
    ["notConfigured", "credit", "rateLimit", "timeout", "provider"].map(
      (name) => `settings.profile.draft.${name}`,
    ),
  );
  for (const bundle of [settings.tr, settings.en]) {
    const messages = keys.map((key) => bundle[key]);
    expect(messages.every(Boolean)).toBe(true);
    expect(new Set(messages).size).toBe(keys.length);
  }
});
