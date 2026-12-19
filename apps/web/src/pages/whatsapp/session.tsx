/** The WhatsApp session: connected (number, gateway version), starting, a QR code to scan, or
 * what went wrong, with Restart session and Reconnect (new QR). Polls every 2 seconds while it
 * is not connected, so the QR code shows the moment WAHA has one and stays fresh. */
import {
  ArrowClockwiseIcon,
  CheckCircleIcon,
  CircleNotchIcon,
  QrCodeIcon,
  WarningCircleIcon,
  WhatsappLogoIcon,
} from "@phosphor-icons/react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useEffect, useRef, useState } from "react";
import { toast } from "sonner";

import { EmptyState } from "@/components/page";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm";
import { useT } from "@/i18n";
import { errorMessage } from "@/lib/api";
import { integrationKeys, whatsappStatusQuery, type WaStatus as SessionStatus } from "@/lib/integrations";
import { cn } from "@/lib/utils";
import { numberOf, prettyNumber, reconnectSession, restartSession, waKeys, type WaStatus } from "@/lib/wa";

const FAST = 2_000;

/** The full connect flow, for the page when WhatsApp is not connected (or in a sheet). */
export function SessionPanel({ wa, compact = false }: { wa: WaStatus; compact?: boolean }) {
  const t = useT();
  if (!wa.channel_id) {
    return (
      <div className="grid place-items-center p-6">
        <EmptyState icon={WhatsappLogoIcon} title={t("Connect WhatsApp")}
          body={t("Connect a WhatsApp number first: Settings > Channels > WhatsApp, then scan the QR code with the phone.")}
          action={<Button asChild><Link to="/channels">{t("Open Channels")}</Link></Button>} />
      </div>
    );
  }
  return <Session channelId={wa.channel_id} wa={wa} compact={compact} />;
}

function Session({ channelId, wa, compact }: { channelId: string; wa: WaStatus; compact: boolean }) {
  const t = useT();
  const qc = useQueryClient();
  const manage = wa.can_manage !== false;
  const q = useQuery({
    ...whatsappStatusQuery(channelId),
    refetchInterval: (s) => (s.state.data?.status === "WORKING" ? 30_000 : FAST),
  });
  const st = q.data;
  const status: SessionStatus = q.error && !st ? "UNREACHABLE" : (st?.status ?? (wa.status as SessionStatus));
  const [confirm, setConfirm] = useState(false);

  // Connected: the page swaps to the chats.
  const was = useRef(status);
  useEffect(() => {
    if (status === "WORKING" && was.current !== "WORKING") void qc.invalidateQueries({ queryKey: waKeys.status });
    was.current = status;
  }, [status, qc]);

  const after = () => {
    void qc.invalidateQueries({ queryKey: integrationKeys.whatsapp(channelId) });
    void qc.invalidateQueries({ queryKey: waKeys.status });
  };
  const restart = useMutation({
    mutationFn: () => restartSession(channelId),
    onSuccess: () => {
      toast.success(t("Restarting the session…"));
      after();
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const reconnect = async () => {
    await reconnectSession(channelId);
    toast.success(t("A new QR code is on its way. Scan it with the phone."));
    after();
  };

  const gateway = st?.gateway ?? wa.gateway;
  const watch = st?.watch ?? wa.watch;
  const number = prettyNumber(st?.number ?? numberOf(wa.me?.id ?? ""));

  return (
    <div className={cn("grid gap-4", compact ? "" : "mx-auto w-full max-w-xl p-4 sm:p-6")}>
      {!compact ? (
        <div className="flex items-center gap-3">
          <span className="grid size-11 place-items-center rounded-full bg-[#25d366] text-white"><WhatsappLogoIcon size={24} weight="fill" /></span>
          <div className="min-w-0">
            <h1 className="text-[18px] font-semibold">{t("WhatsApp")}</h1>
            <p className="text-[13px] text-muted">{t("Your number's connection to this app.")}</p>
          </div>
        </div>
      ) : null}

      {status === "WORKING" ? (
        <div className="flex items-center gap-3 rounded-[var(--radius-md)] border border-ok/25 bg-ok/6 p-4">
          <CheckCircleIcon size={26} weight="fill" className="shrink-0 text-ok" />
          <div className="min-w-0">
            <p className="text-[16px] font-semibold tabular break-all">{number || t("Connected")}</p>
            <p className="truncate text-[12.5px] text-muted">{st?.display || wa.me?.pushName || t("Connected")}</p>
          </div>
        </div>
      ) : status === "STARTING" ? (
        <Starting />
      ) : status === "SCAN_QR_CODE" ? (
        st?.qr && manage ? (
          <div className="grid justify-items-center gap-4 rounded-[var(--radius-md)] border border-border bg-surface-2/40 p-4 sm:flex sm:items-start">
            <div className="rounded-[var(--radius-md)] bg-white p-3 shadow-[var(--shadow-soft)] ring-1 ring-border">
              <img src={st.qr} alt={t("WhatsApp login code")} width={232} height={232} className="block size-58 [image-rendering:pixelated]" />
            </div>
            <div className="grid min-w-0 flex-1 content-start gap-2 text-[13px]">
              <p className="text-[14px] font-semibold">{t("Scan with your phone")}</p>
              <ol className="grid list-decimal gap-1 pl-5 text-muted">
                <li>{t("Open WhatsApp on the phone.")}</li>
                <li>{t("Tap Settings (or the three dots) > Linked devices > Link a device.")}</li>
                <li>{t("Point the camera at this code. It refreshes by itself.")}</li>
              </ol>
              <p className="flex items-center gap-2 text-[12.5px] text-muted"><CircleNotchIcon size={14} className="shrink-0 animate-spin" /> {t("Waiting for the scan…")}</p>
            </div>
          </div>
        ) : (
          <div className="flex items-start gap-3 rounded-[var(--radius-md)] border border-border bg-surface-2/40 p-4 text-[13px]">
            <QrCodeIcon size={20} className="mt-0.5 shrink-0 text-warn" />
            <p className="min-w-0 text-muted">{manage ? t("Loading the code to scan…") : t("The phone is not linked yet. An owner or admin scans a code on this page to connect it.")}</p>
          </div>
        )
      ) : (
        <div role="alert" className="grid gap-1 rounded-[var(--radius-md)] border border-danger/30 bg-danger/6 p-4 text-[13px]">
          <p className="flex items-center gap-2 font-medium"><WarningCircleIcon size={18} weight="fill" className="shrink-0 text-danger" /> {problemTitle(t, status)}</p>
          {st?.error ? <p className="break-words text-muted">{st.error}</p> : null}
          <p className="text-muted">{problemHint(t, status)}</p>
          {watch && watch.tries > 0 ? <p className="text-muted">{t("Trying again by itself (try {n}).", { n: watch.tries })}</p> : null}
        </div>
      )}

      {gateway?.outdated || watch?.told === "trouble" ? (
        <div className="grid gap-1 rounded-[var(--radius-md)] border border-warn/30 bg-warn/8 p-3 text-[12.5px]">
          <p className="font-medium text-warn">{gateway?.outdated ? t("The WhatsApp gateway is out of date") : t("WhatsApp keeps failing to connect")}</p>
          <p className="text-muted">{t("WhatsApp stops accepting old gateway versions. Update WAHA (pull the newest devlikeapro/waha image and restart it); the phone stays logged in. If WhatsApp logged the phone out, press Reconnect and scan the new code.")}</p>
        </div>
      ) : null}

      {gateway ? (
        <p className="text-[12px] text-muted">
          {t("Gateway: WAHA {version} ({engine})", { version: gateway.version, engine: gateway.engine || "NOWEB" })}
          {gateway.age_months !== null && gateway.age_months > 0 ? ` · ${t("{n} months old", { n: gateway.age_months })}` : ""}
        </p>
      ) : null}

      {manage ? (
        <div className="flex flex-wrap gap-2">
          <Button size="sm" variant={status === "WORKING" ? "outline" : "primary"} loading={restart.isPending} onClick={() => restart.mutate()}>
            <ArrowClockwiseIcon size={15} /> {t("Restart session")}
          </Button>
          <Button size="sm" variant="outline" onClick={() => setConfirm(true)}><QrCodeIcon size={15} /> {t("Reconnect (new QR)")}</Button>
          <Button size="sm" variant="ghost" loading={q.isFetching && !q.isLoading} onClick={() => void q.refetch()}>{t("Check again")}</Button>
        </div>
      ) : null}

      <ConfirmDialog open={confirm} onOpenChange={setConfirm} danger
        title={t("Log out and show a new QR code?")}
        body={t("The phone's link to this app is removed. Nothing reaches the AI until the phone scans the new code (WhatsApp > Linked devices > Link a device). Your chats stay on the phone.")}
        confirmLabel={t("Reconnect")} onConfirm={reconnect} />
    </div>
  );
}

/** STARTING, with how long it has been saying so (the watchdog kicks it after about 90 s). */
function Starting() {
  const t = useT();
  const [since] = useState(() => Date.now());
  const [now, setNow] = useState(since);
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);
  const waited = Math.max(0, Math.round((now - since) / 1000));
  return (
    <div className="flex items-center gap-3 rounded-[var(--radius-md)] border border-border bg-surface-2/40 p-4 text-[13px]">
      <CircleNotchIcon size={22} className="shrink-0 animate-spin text-info" />
      <div className="min-w-0">
        <p className="font-medium">{t("Starting the WhatsApp session…")}</p>
        <p className="text-muted">
          {waited < 30 ? t("This usually takes a few seconds. The code to scan appears here.")
            : waited < 90 ? t("Still starting ({s} s). If it hangs, it is restarted by itself.", { s: waited })
              : t("It is taking long ({s} s). Press Restart session, or update the gateway if this keeps happening.", { s: waited })}
        </p>
      </div>
    </div>
  );
}

function problemTitle(t: (s: string) => string, status: SessionStatus): string {
  if (status === "UNREACHABLE") return t("The WhatsApp gateway is not answering");
  if (status === "STOPPED") return t("The session is stopped");
  if (status === "MISSING") return t("There is no session on the gateway yet");
  if (status === "FAILED") return t("The WhatsApp session failed");
  return t("The status is unknown");
}

function problemHint(t: (s: string) => string, status: SessionStatus): string {
  if (status === "UNREACHABLE") return t("Check that the WAHA container is running, then try again.");
  if (status === "FAILED") return t("Press Restart session. If WhatsApp logged the phone out, press Reconnect and scan the new code.");
  return t("Press Restart session to start it again.");
}
