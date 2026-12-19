/** WhatsApp from the connected number, made to feel like WhatsApp itself. On a phone: the chat
 * list full screen, and a chat opens full screen over it (Back returns). On a computer: two
 * panes, like WhatsApp Web. Not connected: the connect flow (QR code, restart, reconnect). */
import { LockSimpleIcon, WhatsappLogoIcon } from "@phosphor-icons/react";
import { useQuery } from "@tanstack/react-query";
import { useNavigate, useSearch } from "@tanstack/react-router";
import { useCallback, useState } from "react";

import { ResponsiveDialog } from "@/components/ui/dialog";
import { useT } from "@/i18n";
import { errorMessage } from "@/lib/api";
import { cn } from "@/lib/utils";
import { chatsQuery, numberOf, waStatusQuery, type AiMode, type WaChat, type WaStatus } from "@/lib/wa";

import { ChatList } from "./chat-list";
import { Conversation } from "./conversation";
import { LinkHint } from "./link-hint";
import { MembersSheet } from "./members";
import { SessionPanel } from "./session";

const FULL_H = "h-[calc(100dvh-3.5rem-env(safe-area-inset-top)-4.5rem-env(safe-area-inset-bottom))] md:h-[calc(100dvh-3.5rem-env(safe-area-inset-top))]";

export function WhatsAppPage() {
  const t = useT();
  const navigate = useNavigate();
  const search = useSearch({ strict: false }) as { chat?: string };
  // Not connected: every 2 seconds, so the page flips to the chats the moment it connects.
  const status = useQuery({ ...waStatusQuery, refetchInterval: (q) => (q.state.data?.connected ? 30_000 : 2_000) });
  const wa = status.data;
  const connected = !!wa?.connected;
  // The chats stay readable while the session briefly reconnects.
  const [wasConnected, setWasConnected] = useState(false);
  if (connected && !wasConnected) setWasConnected(true);
  // Asked for at once, side by side with the status (never one slow call blocking the page);
  // only a page known to have no WhatsApp at all skips it.
  const chats = useQuery(chatsQuery(!wa || !!wa.channel_id));
  const haveChats = !!chats.data?.chats.length;
  const [session, setSession] = useState(false);
  const [people, setPeople] = useState(false);
  const open = search.chat;
  const all = chats.data?.chats ?? [];
  const openChat: WaChat | null = open
    ? (all.find((c) => c.id === open) ?? { id: open, name: numberOf(open), group: open.endsWith("@g.us"), picture: null, unread: 0, last: null, ai: "me" as AiMode })
    : null;
  const onOpen = useCallback((id: string) => void navigate({ to: "/whatsapp", search: { chat: id } }), [navigate]);

  if (status.error && !haveChats) return <p role="alert" className="p-6 text-danger">{errorMessage(status.error)}</p>;
  if (wa && !connected && !wasConnected && !haveChats) return <SessionPanel wa={wa} />;
  // Until the status answers, the list shows as connected (the chats themselves say otherwise).
  const shown: WaStatus = wa ?? { connected: true, channel_id: null, status: "WORKING", me: null, links: [{ id: "", number: "" }] };

  return (
    <div className={cn("flex min-h-[26rem] min-w-0 overflow-hidden", FULL_H)}>
      <div className={cn("min-w-0 flex-col border-r border-[#e9edef] md:flex md:w-[min(26rem,40%)] md:shrink-0 dark:border-[#222d34]", open ? "hidden" : "flex w-full")}>
        {wa && !wa.links.length ? <LinkHint status={wa} /> : null}
        <ChatList wa={shown} chats={all} loading={chats.isLoading || (!chats.data && !chats.error)} error={haveChats ? null : chats.error} open={open} onOpen={onOpen}
          onSession={() => setSession(true)} onPeople={() => setPeople(true)} className="flex min-h-0 flex-1" />
      </div>
      <section aria-label={t("Conversation")}
        className={cn("min-w-0 flex-1 flex-col bg-[#efeae2] dark:bg-[#0b141a]",
          // On a phone the open chat covers the whole screen (the app's bars too), like WhatsApp.
          open ? "fixed inset-0 z-[35] flex h-[100dvh] md:static md:z-auto md:h-auto" : "hidden md:flex")}>
        {openChat ? (
          <Conversation key={openChat.id} chat={openChat} onBack={() => void navigate({ to: "/whatsapp", search: {} })} />
        ) : (
          <div className="grid flex-1 place-items-center border-b-[6px] border-[#25d366] bg-[#f0f2f5] p-6 text-center dark:bg-[#222e35]">
            <span className="grid max-w-sm justify-items-center gap-3">
              <WhatsappLogoIcon size={64} weight="thin" className="text-[#8696a0]" />
              <span className="text-[26px] font-light text-[#41525d] dark:text-[#e9edef]">{t("WhatsApp")}</span>
              <span className="text-[13.5px] text-[#667781] dark:text-[#8696a0]">{t("Pick a chat. Send messages, photos, videos and files from here; your AI answers only you and the people on your access list.")}</span>
              <span className="mt-6 flex items-center gap-1 text-[12px] text-[#8696a0]"><LockSimpleIcon size={12} /> {t("Messages come and go through your own WhatsApp gateway.")}</span>
            </span>
          </div>
        )}
      </section>
      <ResponsiveDialog open={session} onOpenChange={setSession} title={t("Connection")}>
        <SessionPanel wa={shown} compact />
      </ResponsiveDialog>
      {people ? <MembersSheet onClose={() => setPeople(false)} /> : null}
    </div>
  );
}
