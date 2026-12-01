/** The one-time setup of Google and Microsoft sign-in, so the owner can connect as many Gmail
 * and Microsoft (work or personal Outlook.com) accounts as they like: what to create in Google
 * Cloud and Microsoft Entra, the redirect URIs exactly as this server sends them, and where to
 * paste the client ID and secret (saved through the existing integrations API). */
import { CheckCircleIcon, CopyIcon, GoogleLogoIcon, MicrosoftOutlookLogoIcon, WarningCircleIcon } from "@phosphor-icons/react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent, type ReactNode } from "react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import { Field, FormError } from "@/components/ui/field";
import { Pill } from "@/components/ui/pill";
import { Skeleton } from "@/components/ui/skeleton";
import { useT } from "@/i18n";
import { errorMessage } from "@/lib/api";
import { inboxKeys, saveGoogleApp, saveMicrosoftApp, setupQuery, type EmailSetup } from "@/lib/inbox";

type Which = "google" | "microsoft";

/** Both apps (Settings > Email accounts), or one (the Add account dialog). */
export function EmailSetupPanel({ only, onSaved }: { only?: Which; onSaved?: () => void }) {
  const t = useT();
  const { data, isLoading, error } = useQuery(setupQuery);
  if (isLoading) return <Skeleton className="h-40 rounded-[var(--radius-md)]" />;
  if (error || !data) return <p role="alert" className="text-[13px] text-danger">{errorMessage(error)}</p>;
  return (
    <div className="grid gap-3">
      {!data.https ? (
        <p className="flex items-start gap-1.5 rounded-sm bg-warn/10 px-2.5 py-1.5 text-[12.5px] text-warn">
          <WarningCircleIcon size={14} className="mt-0.5 shrink-0" />
          {t("Google and Microsoft need an https address. Open this page at the app's public https address (or set AGENTIC_PUBLIC_URL) so the redirect URIs below are right.")}
        </p>
      ) : null}
      {only !== "microsoft" ? <GoogleBlock s={data} onSaved={onSaved} /> : null}
      {only !== "google" ? <MicrosoftBlock s={data} onSaved={onSaved} /> : null}
    </div>
  );
}

function Block({ icon, title, ready, children }: { icon: ReactNode; title: string; ready: boolean; children: ReactNode }) {
  const t = useT();
  return (
    <section className="grid min-w-0 gap-3 rounded-[var(--radius-md)] border border-border bg-surface p-3.5 sm:p-4">
      <header className="flex min-w-0 items-center gap-2.5">
        <span className="grid size-9 shrink-0 place-items-center rounded-full bg-surface-2">{icon}</span>
        <span className="min-w-0 flex-1 text-[14px] font-medium">{title}</span>
        {ready ? <Pill tone="ok"><CheckCircleIcon size={12} weight="fill" /> {t("Ready")}</Pill> : <Pill tone="warn">{t("Not set up")}</Pill>}
      </header>
      {children}
    </section>
  );
}

function Copy({ label, value }: { label: string; value: string }) {
  const t = useT();
  const copy = () => void navigator.clipboard.writeText(value).then(() => toast.success(t("Copied.")), () => toast.error(t("Copy blocked by the browser.")));
  return (
    <div className="grid min-w-0 gap-1">
      <span className="text-[12px] font-medium text-muted">{label}</span>
      <div className="flex min-w-0 items-start gap-1.5 rounded-sm border border-border bg-surface-2/40 py-1 pr-1 pl-2.5">
        <span className="min-w-0 flex-1 py-1 font-mono text-[12.5px] break-all">{value}</span>
        <button type="button" onClick={copy} aria-label={t("Copy {label}", { label })}
          className="grid size-8 shrink-0 place-items-center rounded-sm text-muted transition-colors hover:bg-surface-2 hover:text-fg">
          <CopyIcon size={14} />
        </button>
      </div>
    </div>
  );
}

function Steps({ items }: { items: string[] }) {
  return (
    <ol className="grid list-decimal gap-1.5 pl-5 text-[13px] text-fg/90 marker:text-muted">
      {items.map((s) => <li key={s} className="pl-1">{s}</li>)}
    </ol>
  );
}

function Scopes({ label, scopes }: { label: string; scopes: string[] }) {
  return (
    <div className="grid min-w-0 gap-1">
      <span className="text-[12px] font-medium text-muted">{label}</span>
      <p className="flex min-w-0 flex-wrap gap-1">
        {scopes.map((s) => <code key={s} className="rounded-sm bg-surface-2 px-1.5 py-0.5 font-mono text-[11.5px] break-all">{s.replace("https://www.googleapis.com/auth/", "")}</code>)}
      </p>
    </div>
  );
}

function AppForm({ which, ready, canConfigure, onSaved, idHint, idCheck }: { which: Which; ready: boolean; canConfigure: boolean; onSaved?: () => void; idHint: string; idCheck: (id: string) => string | undefined }) {
  const t = useT();
  const qc = useQueryClient();
  const [id, setId] = useState("");
  const [secret, setSecret] = useState("");
  const [open, setOpen] = useState(!ready);
  const save = useMutation({
    mutationFn: () => (which === "google" ? saveGoogleApp(id.trim(), secret.trim()) : saveMicrosoftApp(id.trim(), secret.trim())),
    onSuccess: () => {
      toast.success(which === "google" ? t("Google sign-in is set up. Connect your Gmail accounts on the Inbox page.") : t("Microsoft sign-in is set up. Connect your Microsoft accounts on the Inbox page."));
      setId("");
      setSecret("");
      setOpen(false);
      void qc.invalidateQueries({ queryKey: inboxKeys.all });
      onSaved?.();
    },
  });
  if (!canConfigure) return <p className="text-[12.5px] text-muted">{t("Only the owner can set this up.")}</p>;
  if (!open) {
    return <Button variant="outline" size="sm" className="justify-self-start" onClick={() => setOpen(true)}>{t("Replace the client ID and secret")}</Button>;
  }
  const idErr = id.trim() ? idCheck(id.trim()) : undefined;
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (id.trim() && secret.trim().length >= 6 && !idErr) save.mutate();
  };
  return (
    <form onSubmit={submit} className="grid min-w-0 gap-3">
      <Field label={t("Client ID")} value={id} onChange={(e) => setId(e.target.value)} placeholder={idHint} autoComplete="off" spellCheck={false} error={idErr} />
      <Field label={t("Client secret")} type="password" value={secret} onChange={(e) => setSecret(e.target.value)} autoComplete="new-password" hint={t("Stored encrypted. It is never shown again.")} />
      <FormError message={save.error ? errorMessage(save.error) : null} />
      <Button type="submit" className="justify-self-start max-sm:w-full" loading={save.isPending} disabled={!id.trim() || secret.trim().length < 6 || !!idErr}>{t("Save")}</Button>
    </form>
  );
}

function GoogleBlock({ s, onSaved }: { s: EmailSetup; onSaved?: () => void }) {
  const t = useT();
  const g = s.google;
  return (
    <Block icon={<GoogleLogoIcon size={18} className="text-[#ea4335]" />} title={t("Gmail (Google sign-in)")} ready={g.configured}>
      <Steps items={[
        t("In Google Cloud Console, create (or pick) a project and enable the Gmail API and the Google Calendar API."),
        t("OAuth consent screen: choose External, fill in the app name and your email, add the scopes below, and add each Gmail address you will connect as a test user. Then publish the app (In production), so the sign-in does not expire every 7 days; Google shows an unverified-app warning you can pass with Advanced."),
        t("Credentials > Create credentials > OAuth client ID > Web application. Add the authorised JavaScript origin and the redirect URI below, exactly as shown."),
        t("Copy the client ID and client secret here and save. Then connect each Gmail account from the Inbox."),
      ]} />
      {g.javascript_origins.map((o) => <Copy key={o} label={t("Authorised JavaScript origin")} value={o} />)}
      {g.redirect_uris.map((u) => <Copy key={u} label={t("Authorised redirect URI")} value={u} />)}
      <Scopes label={t("Scopes")} scopes={g.scopes} />
      <AppForm which="google" ready={g.configured} canConfigure={s.can_configure} onSaved={onSaved} idHint="1234567890-abc123.apps.googleusercontent.com"
        idCheck={(id) => (id.endsWith(".apps.googleusercontent.com") ? undefined : t("That is not an OAuth Client ID. It ends with .apps.googleusercontent.com (an API key will not work)."))} />
    </Block>
  );
}

function MicrosoftBlock({ s, onSaved }: { s: EmailSetup; onSaved?: () => void }) {
  const t = useT();
  const m = s.microsoft;
  return (
    <Block icon={<MicrosoftOutlookLogoIcon size={18} className="text-[#0a64ad]" />} title={t("Microsoft 365 and Outlook.com (Microsoft sign-in)")} ready={m.configured}>
      <Steps items={[
        t("In the Microsoft Entra admin center (or Azure portal), App registrations > New registration."),
        t("Supported account types: Accounts in any organizational directory and personal Microsoft accounts (so work Microsoft 365 and personal Outlook.com / Hotmail both work)."),
        t("Redirect URI: platform Web, the address below, exactly as shown."),
        t("API permissions > Microsoft Graph > Delegated: add the permissions below (no admin consent needed for your own mailbox)."),
        t("Certificates & secrets > New client secret: copy its Value (not its ID). Copy the Application (client) ID from Overview. Paste both here and save."),
      ]} />
      {m.redirect_uris.map((u) => <Copy key={u} label={t("Redirect URI (Web)")} value={u} />)}
      <Scopes label={t("Delegated permissions")} scopes={m.scopes.filter((x) => !["openid", "profile", "email"].includes(x))} />
      <p className="text-[12.5px] text-muted">{t("Personal Outlook.com accounts are asked for mail and calendar only (Microsoft offers Teams to work accounts).")}</p>
      {m.configured && !m.personal_accounts ? (
        <p className="flex items-start gap-1.5 rounded-sm bg-warn/10 px-2.5 py-1.5 text-[12.5px] text-warn">
          <WarningCircleIcon size={14} className="mt-0.5 shrink-0" />
          {t("The saved app signs in one organization only ({tenant}). Save it again here to allow personal Outlook.com accounts too.", { tenant: m.tenant })}
        </p>
      ) : null}
      <AppForm which="microsoft" ready={m.configured && m.personal_accounts} canConfigure={s.can_configure} onSaved={onSaved} idHint="1a2b3c4d-0000-0000-0000-000000000000"
        idCheck={(id) => (/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(id) ? undefined : t("That is not an Application (client) ID. It looks like 1a2b3c4d-..."))} />
    </Block>
  );
}
