/** My Agentic, Settings > Claude Code on my laptop (api/routers/claude_bridge.py): is the laptop's
 * bridge online, its project folders, the tokens for the bridge and for Claude Code's MCP
 * connection (each shown once), and the latest jobs asked from the chat or WhatsApp. Owner only. */
import { CopyIcon, LaptopIcon, TrashIcon } from "@phosphor-icons/react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";

import { IconTile } from "@/components/page";
import { Button } from "@/components/ui/button";
import { Pill } from "@/components/ui/pill";
import { msg, useT } from "@/i18n";
import { api } from "@/lib/api";

type Folder = { name: string; path: string };
type Token = { id: string; scope: "bridge" | "mcp"; name: string; created: number; last_used: number | null; hint: string };
type Job = { id: string; folder: string; status: string; created: number; finished: number | null; prompt: string; error: string | null };
type Overview = {
  laptop: { online: boolean; machine: string; folders: Folder[]; running: string[]; claude: string; last_seen: number | null };
  tokens: Token[];
  jobs: Job[];
};
type NewToken = Token & { token: string };

const KEY = ["claude-bridge"];
const TONE: Record<string, "ok" | "warn" | "danger" | "info" | "neutral"> = {
  done: "ok",
  running: "info",
  claimed: "info",
  queued: "warn",
  failed: "danger",
  expired: "danger",
  cancelled: "neutral",
};

const STATUS: Record<string, string> = {
  done: msg("Done"),
  running: msg("Running"),
  claimed: msg("Starting"),
  queued: msg("Waiting"),
  failed: msg("Failed"),
  expired: msg("Expired"),
  cancelled: msg("Cancelled"),
};

function statusLabel(t: (key: string) => string, status: string): string {
  const key = STATUS[status];
  return key ? t(key) : status;
}

function when(ts: number | null): string {
  return ts ? new Date(ts * 1000).toLocaleString() : "-";
}

function copy(text: string, done: string, blocked: string) {
  void navigator.clipboard?.writeText(text).then(
    () => toast.success(done),
    () => toast.error(blocked),
  );
}

export function ClaudeBridgeSettings() {
  const t = useT();
  const qc = useQueryClient();
  const { data } = useQuery({ queryKey: KEY, queryFn: () => api<Overview>("/api/claude-bridge"), refetchInterval: 15_000 });
  const [fresh, setFresh] = useState<NewToken | null>(null);
  const make = useMutation({
    mutationFn: (scope: "bridge" | "mcp") => api<NewToken>("/api/claude-bridge/tokens", "POST", { scope }),
    onSuccess: (tok) => {
      setFresh(tok);
      void qc.invalidateQueries({ queryKey: KEY });
    },
  });
  const drop = useMutation({
    mutationFn: (id: string) => api<void>(`/api/claude-bridge/tokens/${id}`, "DELETE"),
    onSuccess: () => void qc.invalidateQueries({ queryKey: KEY }),
  });
  const cancel = useMutation({
    mutationFn: (id: string) => api<Job>(`/api/claude-bridge/jobs/${id}/cancel`, "POST"),
    onSuccess: () => void qc.invalidateQueries({ queryKey: KEY }),
  });
  const lap = data?.laptop;
  const mcpUrl = `${window.location.origin}/api/mcp`;
  const command = fresh?.scope === "mcp" ? `claude mcp add --transport http my-agentic ${mcpUrl} --header "Authorization: Bearer ${fresh.token}"` : "";

  return (
    <div className="grid gap-4 rounded-[var(--radius-md)] border border-border bg-surface p-4 sm:p-5">
      <div className="flex flex-wrap items-center gap-3">
        <IconTile icon={LaptopIcon} tone={lap?.online ? "ok" : "warn"} size="sm" />
        <div className="min-w-0 flex-1">
          <p className="text-[13.5px] font-medium break-words">{lap?.machine || t("No laptop connected yet")}</p>
          <p className="text-[12.5px] text-muted">
            {lap?.last_seen ? t("Last seen {when}", { when: when(lap.last_seen) }) : t("Make a laptop token, then start the bridge on the laptop (docs/REMOTE_CLAUDE.md).")}
            {lap?.claude ? ` · ${lap.claude}` : ""}
          </p>
        </div>
        <Pill tone={lap?.online ? "ok" : "neutral"} live={lap?.online}>
          {lap?.online ? t("Online") : t("Offline")}
        </Pill>
      </div>

      {lap?.folders.length ? (
        <div className="grid gap-1">
          <span className="text-[12.5px] text-muted">{t("Folders Claude Code may work in")}</span>
          <ul className="grid gap-1">
            {lap.folders.map((f) => (
              <li key={f.name} className="flex min-w-0 flex-wrap gap-x-2 text-[13px]">
                <span className="font-medium">{f.name}</span>
                <span className="font-mono text-[12px] break-all text-muted">{f.path}</span>
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      <div className="flex flex-wrap gap-2">
        <Button size="sm" variant="outline" disabled={make.isPending} onClick={() => make.mutate("bridge")}>
          {t("New laptop token")}
        </Button>
        <Button size="sm" variant="outline" disabled={make.isPending} onClick={() => make.mutate("mcp")}>
          {t("New MCP token for Claude Code")}
        </Button>
      </div>

      {fresh ? (
        <div className="grid gap-2 rounded-[var(--radius-sm)] border border-warn/40 bg-warn/5 p-3">
          <p className="text-[12.5px]">{t("Copy it now: it is shown only once. Anyone with it can act as you.")}</p>
          <div className="flex min-w-0 items-center gap-2">
            <code className="min-w-0 flex-1 font-mono text-[12px] break-all">{fresh.token}</code>
            <Button size="icon-sm" variant="ghost" aria-label={t("Copy")} onClick={() => copy(fresh.token, t("Copied."), t("Copy blocked by the browser."))}>
              <CopyIcon size={15} />
            </Button>
          </div>
          {command ? (
            <div className="grid gap-1">
              <span className="text-[12.5px] text-muted">{t("Add it to Claude Code on the laptop:")}</span>
              <div className="flex min-w-0 items-center gap-2">
                <code className="min-w-0 flex-1 font-mono text-[12px] break-all">{command}</code>
                <Button size="icon-sm" variant="ghost" aria-label={t("Copy")} onClick={() => copy(command, t("Copied."), t("Copy blocked by the browser."))}>
                  <CopyIcon size={15} />
                </Button>
              </div>
            </div>
          ) : (
            <span className="text-[12.5px] text-muted">{t("Put it in the bridge's config file on the laptop (token).")}</span>
          )}
        </div>
      ) : null}

      {data?.tokens.length ? (
        <div className="grid gap-1">
          <span className="text-[12.5px] text-muted">{t("Tokens")}</span>
          <ul className="divide-y divide-border">
            {data.tokens.map((tok) => (
              <li key={tok.id} className="flex min-w-0 items-center gap-2 py-1.5 text-[13px]">
                <Pill tone={tok.scope === "mcp" ? "info" : "accent"}>{tok.scope === "mcp" ? t("MCP") : t("Laptop")}</Pill>
                <span className="min-w-0 flex-1 truncate">
                  …{tok.hint} · {t("last used {when}", { when: when(tok.last_used) })}
                </span>
                <Button size="icon-sm" variant="ghost" aria-label={t("Revoke")} disabled={drop.isPending} onClick={() => drop.mutate(tok.id)}>
                  <TrashIcon size={15} />
                </Button>
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      {data?.jobs.length ? (
        <div className="grid gap-1">
          <span className="text-[12.5px] text-muted">{t("Recent Claude Code jobs")}</span>
          <ul className="divide-y divide-border">
            {data.jobs.map((j) => (
              <li key={j.id} className="grid gap-0.5 py-2 text-[13px]">
                <div className="flex min-w-0 flex-wrap items-center gap-2">
                  <Pill tone={TONE[j.status] ?? "neutral"}>{statusLabel(t, j.status)}</Pill>
                  <span className="font-medium">{j.folder}</span>
                  <span className="text-[12px] text-muted">{when(j.created)}</span>
                  {j.status === "queued" ? (
                    <Button size="sm" variant="ghost" disabled={cancel.isPending} onClick={() => cancel.mutate(j.id)}>
                      {t("Cancel")}
                    </Button>
                  ) : null}
                </div>
                <span className="line-clamp-2 break-words text-muted">{j.prompt}</span>
                {j.error ? <span className="text-[12px] break-words text-danger">{j.error}</span> : null}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </div>
  );
}
