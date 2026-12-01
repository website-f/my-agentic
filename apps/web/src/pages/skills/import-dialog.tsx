/** P55: bring in a skill published in the open Agent Skills format (a SKILL.md, e.g. from a
 *  public skills collection on GitHub). It always arrives as a proposal: someone reviews it
 *  (and the safety scan has read it) before any agent uses it.
 *  My Agentic: the owner may also install a skill zip (SKILL.md + references/, as a skill
 *  download or a Claude Code skill folder makes it). It is safety-scanned and published at once. */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { ResponsiveDialog } from "@/components/ui/dialog";
import { Field, FormError, TextareaField } from "@/components/ui/field";
import { Segmented } from "@/components/ui/segmented";
import { t as tr, useT } from "@/i18n";
import { api, errorMessage } from "@/lib/api";
import { skillKeys } from "@/lib/skills";

type From = "link" | "text" | "zip";

function asBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(String(r.result).split(",", 2)[1] ?? "");
    r.onerror = () => reject(r.error);
    r.readAsDataURL(file);
  });
}

export function ImportSkillDialog({ onClose, onDone, isOwner = false }: {
  onClose: () => void;
  onDone: (kind: "proposal" | "skill") => void;
  isOwner?: boolean;
}) {
  const t = useT();
  const qc = useQueryClient();
  const [from, setFrom] = useState<From>("link");
  const [url, setUrl] = useState("");
  const [text, setText] = useState("");
  const [zip, setZip] = useState<File | null>(null);
  const [withPrivate, setWithPrivate] = useState(false);
  const go = useMutation({
    mutationFn: async (): Promise<{ kind: "proposal" | "skill"; name: string }> => {
      if (from === "zip" && zip) {
        const r = await api<{ skill: { name: string } }>("/api/skills/import-zip", "POST", {
          filename: zip.name, data: await asBase64(zip), private: withPrivate,
        });
        return { kind: "skill", name: r.skill.name };
      }
      const r = await api<{ proposal: { name: string } }>("/api/skills/import", "POST", from === "link" ? { url: url.trim() } : { text });
      return { kind: "proposal", name: r.proposal.name };
    },
    onSuccess: (r) => {
      void qc.invalidateQueries({ queryKey: skillKeys.all });
      toast.success(r.kind === "skill"
        ? tr("Installed {name}. Agents can use it now.", { name: r.name })
        : tr("Imported {name}. It waits for review under Proposals.", { name: r.name }));
      onDone(r.kind);
    },
  });
  const ready = from === "link" ? url.trim().startsWith("https://") : from === "text" ? text.trim().length > 40 : !!zip && zip.size < 5_000_000;
  const options = [{ value: "link" as From, label: t("Link") }, { value: "text" as From, label: t("Paste text") }];
  if (isOwner) options.push({ value: "zip", label: t("Zip file") });
  return (
    <ResponsiveDialog open onOpenChange={(o) => !o && !go.isPending && onClose()}
      title={t("Import a skill")}
      description={from === "zip"
        ? t("A skill zip (SKILL.md with its references folder), from a skill download, Claude Code or another My Agentic. It is checked for safety and installed at once.")
        : t("A skill someone published in the open Agent Skills format (a SKILL.md). It is checked for safety and waits for your review before any agent uses it.")}
      className="sm:max-w-xl"
      footer={<>
        <Button variant="outline" onClick={onClose} disabled={go.isPending}>{t("Cancel")}</Button>
        <Button loading={go.isPending} disabled={!ready} onClick={() => go.mutate()}>{t("Import")}</Button>
      </>}>
      <form className="grid grid-cols-[minmax(0,1fr)] gap-4" onSubmit={(e) => { e.preventDefault(); if (ready && !go.isPending) go.mutate(); }}>
        <Segmented<From> label={t("From")} value={from} onChange={(v) => { setFrom(v); go.reset(); }}
          options={options}
          className="w-full sm:w-fit [&>button]:flex-1 [&>button]:justify-center" />
        {from === "link" ? (
          <Field label={t("Link to the SKILL.md")} type="url" inputMode="url" value={url} onChange={(e) => setUrl(e.target.value)} autoFocus
            placeholder="https://github.com/…/SKILL.md"
            hint={t("A GitHub page of the skill or its folder works; only the SKILL.md is brought in, not scripts.")} />
        ) : from === "text" ? (
          <TextareaField label="SKILL.md" value={text} onChange={(e) => setText(e.target.value)} rows={10} autoFocus
            placeholder={"---\nname: …\ndescription: …\n---\n…"} hint={t("Starts with a name and a description between --- lines.")} />
        ) : (
          <div className="grid gap-3">
            <label className="grid gap-1.5 text-sm">
              <span className="font-medium">{t("Skill zip")}</span>
              <input type="file" accept=".zip,application/zip" onChange={(e) => setZip(e.target.files?.[0] ?? null)}
                className="text-sm file:mr-3 file:rounded-md file:border file:border-border file:bg-transparent file:px-3 file:py-1.5" />
              <span className="text-[12px] text-muted">{t("Up to 5 MB. Scripts are listed, never run.")}</span>
            </label>
            <label className="flex items-start gap-2 text-sm">
              <input type="checkbox" className="mt-1 accent-[var(--accent)]" checked={withPrivate} onChange={(e) => setWithPrivate(e.target.checked)} />
              <span>{t("Also bring in its company and supplier files (bidder profile, suppliers, lessons). Only for your own copy.")}</span>
            </label>
          </div>
        )}
        <FormError message={go.error ? errorMessage(go.error) : null} />
      </form>
    </ResponsiveDialog>
  );
}
