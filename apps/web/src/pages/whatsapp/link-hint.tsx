/** No phone of the owner's is linked yet: one code, sent from their phone, links it (so the AI
 * knows the messages from that number are the owner's). */
import { WhatsappLogoIcon } from "@phosphor-icons/react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { useT } from "@/i18n";
import { errorMessage } from "@/lib/api";
import { linkCode, numberOf, prettyNumber, waKeys, type WaStatus } from "@/lib/wa";

export function LinkHint({ status }: { status: WaStatus }) {
  const t = useT();
  const qc = useQueryClient();
  const [code, setCode] = useState<{ code: string; url: string | null } | null>(null);
  const get = useMutation({
    mutationFn: () => linkCode(status.channel_id ?? ""),
    onSuccess: setCode,
    onError: (e) => toast.error(errorMessage(e)),
  });
  useEffect(() => {
    if (!code) return;
    const poll = setInterval(() => void qc.invalidateQueries({ queryKey: waKeys.status }), 5000);
    const stop = setTimeout(() => clearInterval(poll), 10 * 60_000);
    return () => {
      clearInterval(poll);
      clearTimeout(stop);
    };
  }, [code, qc]);
  const number = prettyNumber(numberOf(status.me?.id ?? ""));
  return (
    <div className="m-3 grid gap-2 rounded-[var(--radius-md)] border border-accent/30 bg-accent-soft/40 p-3 text-[12.5px]">
      <p className="font-medium">{t("Link your own phone number so the AI knows it's you.")}</p>
      {code ? (
        <>
          <p>{t("From your phone, send this to {number}:", { number })}</p>
          <p className="rounded-sm bg-surface px-3 py-2 text-center font-mono text-[16px] font-semibold tracking-[0.15em] select-all">LINK {code.code}</p>
          {code.url ? <Button size="sm" asChild><a href={code.url} target="_blank" rel="noreferrer"><WhatsappLogoIcon size={15} /> {t("Open WhatsApp")}</a></Button> : null}
          <p className="flex items-center gap-1.5 text-[11.5px] text-muted"><span className="size-1.5 animate-pulse rounded-full bg-accent" /> {t("Waiting for your message… (code valid 10 minutes)")}</p>
        </>
      ) : (
        <Button size="sm" variant="outline" className="justify-self-start" loading={get.isPending} disabled={!status.channel_id} onClick={() => get.mutate()}>{t("Get a link code")}</Button>
      )}
    </div>
  );
}
