import { useMutation } from "@tanstack/react-query";
import { useState } from "react";

import { ApiError, apiRequest } from "@/lib/api-client";
import { useTranslation } from "@/lib/i18n/use-translation";

interface NewKurum {
  name: string;
  industry: string;
}

interface ProfileDraft {
  found: boolean;
  draft: string;
  sources: { title: string; url: string }[];
}

export function profileDraftRequest(website: string, company?: NewKurum) {
  const site = website.trim() ? { website: website.trim() } : {};
  if (!company) return { path: "/tenants/me/profile/draft", body: site };
  return {
    path: "/admin/tenants/profile-draft",
    body: {
      name: company.name.trim(),
      ...(company.industry.trim() && { industry: company.industry.trim() }),
      ...site,
    },
  };
}

export function profileDraftErrorKey(status: number) {
  switch (status) {
    case 412:
      return "settings.profile.draft.notConfigured";
    case 402:
      return "settings.profile.draft.credit";
    case 429:
      return "settings.profile.draft.rateLimit";
    case 504:
      return "settings.profile.draft.timeout";
    default:
      return "settings.profile.draft.provider";
  }
}

export function useProfileDraft(company?: NewKurum) {
  const { t } = useTranslation();
  const [website, setWebsite] = useState("");
  const [sources, setSources] = useState<ProfileDraft["sources"]>([]);
  const mutation = useMutation({
    gcTime: 0,
    retry: false,
    mutationFn: ({ path, body }: ReturnType<typeof profileDraftRequest>) =>
      apiRequest<ProfileDraft>(path, { method: "POST", body }),
  });

  function generate(apply: (value: string) => boolean) {
    mutation.mutate(profileDraftRequest(website, company), {
      onSuccess(result) {
        if (result.found && apply(result.draft)) setSources(result.sources);
      },
    });
  }

  function reset() {
    mutation.reset();
    setWebsite("");
    setSources([]);
  }

  return {
    website,
    setWebsite,
    sources,
    generate,
    reset,
    dismiss: mutation.reset,
    enabled: !company || !!company.name.trim(),
    pending: mutation.isPending,
    notFound: mutation.data?.found === false,
    error: mutation.isError
      ? t(profileDraftErrorKey(mutation.error instanceof ApiError ? mutation.error.status : 0))
      : null,
  };
}
