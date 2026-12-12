import { useState, type FormEvent } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Textarea } from "@/components/ui/textarea";
import {
  digitalAuditErrorCode,
  useCreateDigitalAudit,
  type AuditConfig,
  type AuditDetail,
  type CreateAuditInput,
} from "@/hooks/use-digital-audits";

type Field = "url" | "competitors" | "notes" | "form";
type Problem = { field: Field; message: string };

const invalidUrl = "Geçerli, herkese açık bir site adresi girin.";
const notesLimit = 2000;
const initialDraft = {
  url: "",
  competitors: "",
  notes: "",
  mode: "full" as CreateAuditInput["mode"],
  quality: "standard" as CreateAuditInput["quality"],
};

function creationProblem(error: unknown): Problem {
  switch (digitalAuditErrorCode(error)) {
    case "invalid_url":
      return { field: "url", message: invalidUrl };
    case "invalid_competitors":
      return { field: "competitors", message: "Rakip site adreslerini kontrol edin." };
    case "invalid_notes":
      return {
        field: "notes",
        message: "Ek notu kontrol edin. En fazla 2000 karakter girebilirsiniz.",
      };
    case "queue_full":
      return {
        field: "form",
        message: "Sırada çok fazla denetim var. Biri bitince yeniden deneyin.",
      };
    case "audit_runner_unconfigured":
      return { field: "form", message: "Denetim servisi henüz yapılandırılmadı." };
    default:
      return { field: "form", message: "Denetim başlatılamadı. Yeniden deneyin." };
  }
}

export function AuditForm({
  config,
  onCreated,
}: {
  config: AuditConfig;
  onCreated: (detail: AuditDetail) => void;
}) {
  const create = useCreateDigitalAudit();
  const [draft, setDraft] = useState(initialDraft);
  const [problem, setProblem] = useState<Problem | null>(null);
  const quality =
    config.qualities.find((item) => item.key === draft.quality)?.key ?? config.qualities[0]?.key;

  function update<K extends keyof typeof draft>(field: K, value: (typeof draft)[K]) {
    setDraft((previous) => ({ ...previous, [field]: value }));
    if (problem?.field === field || problem?.field === "form") setProblem(null);
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (create.isPending || !quality) return;
    const site = draft.url.trim();
    const url = /^[a-z][a-z\d+.-]*:\/\//i.test(site) ? site : `https://${site}`;
    if (!site || !URL.canParse(url)) {
      setProblem({ field: "url", message: site ? invalidUrl : "Site adresini girin." });
      return;
    }
    const competitors = draft.competitors
      .split("\n")
      .map((line) => line.trim())
      .filter(Boolean);
    if (competitors.length > config.max_competitors) {
      setProblem({
        field: "competitors",
        message: `En fazla ${config.max_competitors} rakip site girebilirsiniz.`,
      });
      return;
    }
    setProblem(null);
    const { notes, mode } = draft;
    let detail: AuditDetail;
    try {
      detail = await create.mutateAsync({ url, competitors, notes, mode, quality, language: "tr" });
    } catch (error) {
      setProblem(creationProblem(error));
      return;
    }
    setDraft(initialDraft);
    toast.success("Denetim sıraya alındı.");
    onCreated(detail);
  }

  function errorFor(field: Field) {
    return (
      problem?.field === field && (
        <p role="alert" id={`audit-${field}-error`} className="text-destructive text-sm">
          {problem.message}
        </p>
      )
    );
  }

  function describedBy(field: Field, helper = "") {
    return (
      [helper, problem?.field === field && `audit-${field}-error`].filter(Boolean).join(" ") ||
      undefined
    );
  }

  return (
    <Card className="min-w-0">
      <CardHeader>
        <h2 className="text-lg font-semibold">Yeni denetim</h2>
      </CardHeader>
      <CardContent>
        <form className="grid gap-5" noValidate onSubmit={submit}>
          <div className="grid min-w-0 gap-2">
            <Label htmlFor="audit-url">Site adresi</Label>
            <Input
              id="audit-url"
              required
              disabled={create.isPending}
              inputMode="url"
              autoCapitalize="none"
              spellCheck={false}
              placeholder="https://ornek.com"
              value={draft.url}
              onChange={(e) => update("url", e.target.value)}
              aria-invalid={problem?.field === "url"}
              aria-describedby={describedBy("url")}
            />
            {errorFor("url")}
          </div>
          <div className="grid min-w-0 gap-2">
            <Label htmlFor="audit-competitors">Rakip siteler</Label>
            <Textarea
              id="audit-competitors"
              disabled={create.isPending}
              value={draft.competitors}
              onChange={(e) => update("competitors", e.target.value)}
              autoCapitalize="none"
              spellCheck={false}
              aria-invalid={problem?.field === "competitors"}
              aria-describedby={describedBy("competitors", "audit-competitors-help")}
            />
            <p id="audit-competitors-help" className="text-muted-foreground text-xs">
              Her satıra bir site yazın (en fazla {config.max_competitors}). Boş bırakırsanız
              rakipler otomatik seçilir.
            </p>
            {errorFor("competitors")}
          </div>
          <div className="grid min-w-0 gap-2">
            <Label htmlFor="audit-notes">Ek not</Label>
            <Textarea
              id="audit-notes"
              disabled={create.isPending}
              value={draft.notes}
              maxLength={notesLimit}
              onChange={(e) => update("notes", e.target.value)}
              aria-invalid={problem?.field === "notes"}
              aria-describedby={describedBy("notes", "audit-notes-help audit-notes-count")}
            />
            <div className="text-muted-foreground flex flex-wrap justify-between gap-x-3 gap-y-1 text-xs">
              <p id="audit-notes-help">Hedef kitle, odaklanılacak kategori gibi bağlam.</p>
              <span id="audit-notes-count" className="tabular-nums">
                {draft.notes.length} / {notesLimit}
              </span>
            </div>
            {errorFor("notes")}
          </div>
          <fieldset className="grid min-w-0 gap-2">
            <legend className="mb-2 text-sm font-medium" id="audit-mode">
              Kapsam
            </legend>
            <RadioGroup
              aria-labelledby="audit-mode"
              value={draft.mode}
              disabled={create.isPending}
              onValueChange={(mode: CreateAuditInput["mode"]) => update("mode", mode)}
              className="flex flex-wrap gap-x-5 gap-y-3"
            >
              <Label htmlFor="audit-full">
                <RadioGroupItem value="full" id="audit-full" />
                Tam denetim
              </Label>
              <Label htmlFor="audit-quick">
                <RadioGroupItem value="quick" id="audit-quick" />
                Hızlı özet
              </Label>
            </RadioGroup>
          </fieldset>
          <fieldset className="grid min-w-0 gap-2">
            <legend className="mb-2 text-sm font-medium" id="audit-quality">
              Kalite
            </legend>
            <RadioGroup
              aria-labelledby="audit-quality"
              value={quality}
              disabled={create.isPending}
              onValueChange={(value: CreateAuditInput["quality"]) => update("quality", value)}
              className="grid min-w-0 gap-3 sm:grid-cols-2"
            >
              {config.qualities.map(({ key, model, max_budget_usd }) => (
                <Label
                  key={key}
                  htmlFor={`audit-${key}`}
                  className="min-w-0 cursor-pointer items-start rounded-md border p-3"
                >
                  <RadioGroupItem value={key} id={`audit-${key}`} />
                  <span className="grid min-w-0 gap-1">
                    <span>{key === "standard" ? "Standart" : "Yüksek"}</span>
                    <span className="text-muted-foreground text-xs leading-relaxed font-normal wrap-anywhere">
                      {model} · üst sınır {max_budget_usd.toLocaleString("tr-TR")} USD
                    </span>
                  </span>
                </Label>
              ))}
            </RadioGroup>
          </fieldset>
          <p className="text-muted-foreground text-sm">
            Bir denetim yaklaşık 20 ile {config.max_minutes} dakika sürer ve yapay zekâ kullanım
            bedeli oluşturur. Aynı anda tek denetim çalışır; diğerleri sıraya girer.
          </p>
          {errorFor("form")}
          <Button
            type="submit"
            className="justify-self-start"
            disabled={create.isPending || !quality}
          >
            Denetimi başlat
          </Button>
        </form>
      </CardContent>
    </Card>
  );
}
