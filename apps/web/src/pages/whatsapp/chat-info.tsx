/** A chat's info sheet (tap the chat's name, or the menu): who it is, whether your AI answers
 * here, which AI and its instructions, a summary of the chat, and the people with access.
 * Since 19 Dec 2026 the AI answers only you and the people on your access list, in any chat:
 * the old "everyone" choice means the same as "on". */
import { ListBulletsIcon, RobotIcon, UsersThreeIcon } from "@phosphor-icons/react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";

import { Markdown } from "@/components/markdown";
import { Button } from "@/components/ui/button";
import { ResponsiveDialog } from "@/components/ui/dialog";
import { Segmented } from "@/components/ui/segmented";
import { Select } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { useT } from "@/i18n";
import { errorMessage } from "@/lib/api";
import { chatAi, numberOf, prettyNumber, ruleQuery, saveRule, waKeys, type WaChat } from "@/lib/wa";
import { agentsQuery } from "@/lib/work";

import { Avatar } from "./chat-list";
import { MembersSheet } from "./members";

const NO_AGENT = "default";
type OnOff = "off" | "on";

export function ChatInfo({ chat, onClose }: { chat: WaChat; onClose: () => void }) {
  const t = useT();
  const qc = useQueryClient();
  const { data: rule, isLoading } = useQuery(ruleQuery(chat.id));
  const { data: agents = [] } = useQuery(agentsQuery);
  const [mode, setMode] = useState<OnOff | null>(null);
  const [agent, setAgent] = useState<string | null>(null);
  const [instructions, setInstructions] = useState<string | null>(null);
  const [summary, setSummary] = useState<string | null>(null);
  const [people, setPeople] = useState(false);
  const saved: OnOff = (rule?.mode ?? "me") === "off" ? "off" : "on";
  const cur = { mode: mode ?? saved, agent: agent ?? rule?.agent_id ?? NO_AGENT, instructions: instructions ?? rule?.instructions ?? "" };
  const active = agents.filter((a) => a.status === "active" && !a.clone_of);

  const save = useMutation({
    mutationFn: () => saveRule(chat.id, { mode: cur.mode === "off" ? "off" : "me", agent_id: cur.agent === NO_AGENT ? null : cur.agent, instructions: cur.instructions, name: chat.name }),
    onSuccess: (r) => {
      qc.setQueryData(waKeys.rule(chat.id), r);
      void qc.invalidateQueries({ queryKey: waKeys.chats });
      toast.success(t("Saved."));
      onClose();
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const summarize = useMutation({
    mutationFn: () => chatAi(chat.id, "summarize", "", chat.name),
    onSuccess: (r) => setSummary(r.text),
    onError: (e) => toast.error(errorMessage(e)),
  });

  return (
    <>
      <ResponsiveDialog open onOpenChange={(o) => !o && onClose()} title={t("Chat info")}
        footer={<><Button variant="ghost" onClick={onClose}>{t("Close")}</Button><Button loading={save.isPending} disabled={isLoading} onClick={() => save.mutate()}>{t("Save")}</Button></>}>
        <div className="grid gap-5">
          <div className="grid justify-items-center gap-2 text-center">
            <Avatar chat={chat} size={84} />
            <div className="min-w-0">
              <p className="text-[18px] font-semibold break-words">{chat.name || numberOf(chat.id)}</p>
              <p className="text-[13px] text-muted">{chat.group ? t("Group") : prettyNumber(numberOf(chat.id))}</p>
            </div>
            <div className="flex flex-wrap justify-center gap-2">
              <Button size="sm" variant="outline" loading={summarize.isPending} onClick={() => summarize.mutate()}><ListBulletsIcon size={15} /> {t("Summarize chat")}</Button>
              <Button size="sm" variant="outline" onClick={() => setPeople(true)}><UsersThreeIcon size={15} /> {t("People with access")}</Button>
            </div>
          </div>

          <section className="grid gap-3 border-t border-border pt-4">
            <h3 className="flex items-center gap-1.5 text-[14px] font-semibold"><RobotIcon size={17} className="text-accent" /> {t("AI in this chat")}</h3>
            {isLoading ? <Skeleton className="h-24" /> : (
              <>
                <Segmented label={t("AI in this chat")} value={cur.mode} onChange={setMode} className="w-full [&>button]:flex-1 [&>button]:justify-center"
                  options={[{ value: "off", label: t("Off") }, { value: "on", label: t("On") }]} />
                <p className="text-[12.5px] text-muted">
                  {cur.mode === "off"
                    ? t("The AI stays quiet in this chat, even for you.")
                    : t("Your AI answers only you and the people on your access list (within their level and limits). Everyone else in this chat gets no answer: you chat with them yourself.")}
                  {chat.group && cur.mode === "on" ? ` ${t("In groups it answers only when your number is @mentioned or someone replies to it.")}` : ""}
                </p>
                {cur.mode === "on" ? (
                  <>
                    <Select label={t("Which AI answers")} value={cur.agent} onValueChange={setAgent}
                      options={[{ value: NO_AGENT, label: t("My default AI") }, ...active.map((a) => ({ value: a.id, label: a.name }))]} />
                    <label className="grid gap-1.5">
                      <span className="text-[13px] font-medium">{t("Instructions for this chat (optional)")}</span>
                      <textarea value={cur.instructions} onChange={(e) => setInstructions(e.target.value)} rows={3} maxLength={2000}
                        placeholder={t("e.g. Answer in Malay, keep it short, never promise prices.")}
                        className="w-full rounded-sm border border-border bg-surface px-3 py-2 text-[13.5px] focus-visible:border-accent focus-visible:outline-none" />
                    </label>
                  </>
                ) : null}
              </>
            )}
          </section>
        </div>
      </ResponsiveDialog>
      <ResponsiveDialog open={summary !== null} onOpenChange={(o) => !o && setSummary(null)} title={t("Chat summary")}>
        <div className="text-[13.5px]"><Markdown>{summary ?? ""}</Markdown></div>
      </ResponsiveDialog>
      {people ? <MembersSheet onClose={() => setPeople(false)} /> : null}
    </>
  );
}
