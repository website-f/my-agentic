/** One chat, like WhatsApp: a header (back, avatar, name; tap for chat info), the messages on
 * WhatsApp's wallpaper with day chips that stay on top while scrolling, older messages loaded
 * when you scroll up, new ones arriving live, a jump-to-bottom button with the count of new
 * messages, and the composer pinned to the bottom. Drop files on it to send them. */
import { ArrowLeftIcon, CaretDownIcon, DotsThreeVerticalIcon, InfoIcon, ListBulletsIcon } from "@phosphor-icons/react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";

import { Markdown } from "@/components/markdown";
import { ResponsiveDialog } from "@/components/ui/dialog";
import { Menu, MenuContent, MenuItem, MenuTrigger } from "@/components/ui/menu";
import { Skeleton } from "@/components/ui/skeleton";
import { locale, useT } from "@/i18n";
import { errorMessage } from "@/lib/api";
import { cn } from "@/lib/utils";
import { chatAi, markSeen, messagesQuery, numberOf, olderMessages, prettyNumber, waKeys, type WaChat, type WaMessage } from "@/lib/wa";
import { dayKind, layout, mergeMessages, type Run } from "@/lib/wa-ui";

import { Bubble, time } from "./bubble";
import { ChatInfo } from "./chat-info";
import { Avatar } from "./chat-list";
import { Composer, type ComposerHandle } from "./composer";
import { MediaViewer } from "./viewer";

const NEAR_BOTTOM = 120;
const NEAR_TOP = 160;

const tsOf = (m: WaMessage) => m.ts || Math.floor(new Date(m.at).getTime() / 1000);

function useDayLabel() {
  const t = useT();
  return (iso: string) => {
    const d = dayKind(iso);
    if (d.kind === "today") return t("Today");
    if (d.kind === "yesterday") return t("Yesterday");
    if (d.kind === "weekday") return d.at.toLocaleDateString(locale(), { weekday: "long" });
    return d.at.toLocaleDateString(locale(), { day: "numeric", month: "long", year: d.withYear ? "numeric" : undefined });
  };
}

export function Conversation({ chat, onBack }: { chat: WaChat; onBack: () => void }) {
  const t = useT();
  const qc = useQueryClient();
  const dayLabel = useDayLabel();
  const latest = useQuery(messagesQuery(chat.id));
  const [older, setOlder] = useState<WaMessage[]>([]);
  const [noMore, setNoMore] = useState(false);
  const [loadingOlder, setLoadingOlder] = useState(false);
  const [replyTo, setReplyTo] = useState<WaMessage | null>(null);
  const [viewer, setViewer] = useState<WaMessage | null>(null);
  const [info, setInfo] = useState(false);
  const [summary, setSummary] = useState<string | null>(null);
  const [flash, setFlash] = useState<string | null>(null);
  const [atBottom, setAtBottom] = useState(true);
  const [fresh, setFresh] = useState(0);
  const [dragging, setDragging] = useState(false);
  const scroller = useRef<HTMLDivElement>(null);
  const composer = useRef<ComposerHandle>(null);
  const keepFrom = useRef<number | null>(null); // scrollHeight before older messages went in
  const seenIds = useRef<Set<string>>(new Set());
  const first = useRef(true);

  const messages = useMemo(() => mergeMessages(older, latest.data?.messages), [older, latest.data]);
  const days = useMemo(() => {
    const out: { day: string; at: string; rows: Run[] }[] = [];
    for (const r of layout(messages)) {
      if (r.newDay || !out.length) out.push({ day: r.day, at: r.m.at, rows: [] });
      out[out.length - 1]!.rows.push(r);
    }
    return out;
  }, [messages]);
  const byId = useMemo(() => new Map(messages.map((m) => [m.id, m])), [messages]);
  const quotedName = useCallback((m: WaMessage): string | null => {
    if (!m.reply_to) return null;
    const q = byId.get(m.reply_to.id);
    if (q) return q.from_me ? t("You") : q.sender_name || prettyNumber(numberOf(q.sender));
    if (m.reply_to.sender) return prettyNumber(numberOf(m.reply_to.sender));
    return chat.group ? null : chat.name;
  }, [byId, chat.group, chat.name, t]);

  // Opening a chat (and new messages in it while it is open) marks it read.
  const lastIncoming = [...messages].reverse().find((m) => !m.from_me)?.id;
  useEffect(() => {
    markSeen(chat.id).then(() => qc.invalidateQueries({ queryKey: waKeys.chats })).catch(() => {});
  }, [chat.id, lastIncoming, qc]);

  const toBottom = useCallback((smooth: boolean) => {
    const el = scroller.current;
    if (el) el.scrollTo({ top: el.scrollHeight, behavior: smooth ? "smooth" : "auto" });
    setFresh(0);
  }, []);

  // Keep the newest message in view: on opening, when you are at the bottom, or when you sent
  // it. Otherwise count what arrived for the jump-to-bottom button.
  useLayoutEffect(() => {
    const el = scroller.current;
    if (!el || !messages.length) return;
    if (keepFrom.current !== null) {
      el.scrollTop += el.scrollHeight - keepFrom.current; // older ones went in above
      keepFrom.current = null;
      messages.forEach((m) => seenIds.current.add(m.id));
      return;
    }
    const added = messages.filter((m) => !seenIds.current.has(m.id));
    messages.forEach((m) => seenIds.current.add(m.id));
    if (first.current) {
      first.current = false;
      el.scrollTop = el.scrollHeight;
      return;
    }
    if (!added.length) return;
    if (atBottom || added.some((m) => m.from_me)) toBottom(true);
    else setFresh((n) => n + added.filter((m) => !m.from_me).length);
  }, [messages, atBottom, toBottom]);

  const loadOlder = useCallback(async () => {
    const el = scroller.current;
    const oldest = messages[0];
    if (!el || !oldest || loadingOlder || noMore) return;
    setLoadingOlder(true);
    try {
      const r = await olderMessages(chat.id, tsOf(oldest));
      const known = new Set(messages.map((m) => m.id));
      const fresh = r.messages.filter((m) => !known.has(m.id));
      if (!fresh.length || r.more === false) setNoMore(true);
      if (fresh.length) {
        keepFrom.current = el.scrollHeight;
        setOlder((o) => mergeMessages(fresh, o));
      }
    } catch (e) {
      toast.error(errorMessage(e));
      setNoMore(true);
    } finally {
      setLoadingOlder(false);
    }
  }, [chat.id, messages, loadingOlder, noMore]);

  const onScroll = () => {
    const el = scroller.current;
    if (!el) return;
    const bottom = el.scrollHeight - el.scrollTop - el.clientHeight < NEAR_BOTTOM;
    if (bottom !== atBottom) setAtBottom(bottom);
    if (bottom && fresh) setFresh(0);
    if (el.scrollTop < NEAR_TOP) void loadOlder();
  };

  const jump = useCallback((id: string) => {
    const el = scroller.current?.querySelector<HTMLElement>(`[data-mid="${CSS.escape(id)}"]`);
    if (!el) {
      toast.info(t("That message is further up. Scroll up to load it."));
      return;
    }
    el.scrollIntoView({ behavior: "smooth", block: "center" });
    setFlash(id);
    window.setTimeout(() => setFlash((f) => (f === id ? null : f)), 1600);
  }, [t]);
  const reply = useCallback((m: WaMessage) => setReplyTo(m), []);
  const openMedia = useCallback((m: WaMessage) => setViewer(m), []);

  const summarize = useMutation({
    mutationFn: () => chatAi(chat.id, "summarize", "", chat.name),
    onSuccess: (r) => setSummary(r.text),
    onError: (e) => toast.error(errorMessage(e)),
  });

  const name = chat.name || prettyNumber(numberOf(chat.id));
  const sub = [chat.group ? t("Group") : prettyNumber(numberOf(chat.id)), chat.ai === "off" ? t("AI off") : ""].filter(Boolean).join(" · ");

  return (
    <div className="relative flex h-full min-h-0 flex-col"
      onDragOver={(e) => { if (e.dataTransfer.types.includes("Files")) { e.preventDefault(); setDragging(true); } }}
      onDragLeave={(e) => { if (e.currentTarget === e.target) setDragging(false); }}
      onDrop={(e) => { if (e.dataTransfer.files.length) { e.preventDefault(); setDragging(false); composer.current?.addFiles([...e.dataTransfer.files]); } }}>
      <header className="flex shrink-0 items-center gap-1 bg-[#f0f2f5] px-1 py-1.5 pt-[max(0.375rem,env(safe-area-inset-top))] dark:bg-[#202c33] md:px-3 md:pt-1.5">
        <button type="button" onClick={onBack} aria-label={t("Back")} className="grid size-10 shrink-0 place-items-center rounded-full text-[#54656f] hover:bg-black/5 md:hidden dark:text-[#aebac1]"><ArrowLeftIcon size={22} /></button>
        <button type="button" onClick={() => setInfo(true)} className="flex min-w-0 flex-1 items-center gap-3 rounded-[8px] py-0.5 pr-2 text-left" aria-label={t("Chat info for {name}", { name })}>
          <Avatar chat={chat} size={40} />
          <span className="grid min-w-0">
            <span className="truncate text-[16px] font-medium text-[#111b21] dark:text-[#e9edef]">{name}</span>
            <span className="truncate text-[12.5px] text-[#667781] dark:text-[#8696a0]">{sub}</span>
          </span>
        </button>
        <button type="button" onClick={() => summarize.mutate()} disabled={summarize.isPending} aria-label={t("Summarize chat")} title={t("Summarize chat")}
          className={cn("grid size-10 shrink-0 place-items-center rounded-full text-[#54656f] hover:bg-black/5 dark:text-[#aebac1] dark:hover:bg-white/5", summarize.isPending && "animate-pulse")}>
          <ListBulletsIcon size={21} />
        </button>
        <Menu>
          <MenuTrigger asChild>
            <button type="button" aria-label={t("More options")} className="grid size-10 shrink-0 place-items-center rounded-full text-[#54656f] hover:bg-black/5 dark:text-[#aebac1] dark:hover:bg-white/5"><DotsThreeVerticalIcon size={22} weight="bold" /></button>
          </MenuTrigger>
          <MenuContent>
            <MenuItem icon={<InfoIcon />} onSelect={() => setInfo(true)}>{t("Chat info and AI")}</MenuItem>
            <MenuItem icon={<ListBulletsIcon />} onSelect={() => summarize.mutate()}>{t("Summarize chat")}</MenuItem>
          </MenuContent>
        </Menu>
      </header>

      <div ref={scroller} onScroll={onScroll} role="log" aria-label={t("Messages")} aria-live="polite"
        className="min-h-0 flex-1 overflow-y-auto overscroll-contain bg-[#efeae2] bg-[radial-gradient(rgba(0,0,0,0.045)_1px,transparent_1px)] [background-size:16px_16px] pb-2 dark:bg-[#0b141a] dark:bg-[radial-gradient(rgba(255,255,255,0.035)_1px,transparent_1px)]">
        {latest.isLoading ? (
          <div className="grid gap-2 p-4">{[0, 1, 2, 3, 4].map((i) => <Skeleton key={i} className={cn("h-10 w-3/5 rounded-[8px]", i % 2 && "justify-self-end")} />)}</div>
        ) : latest.error ? (
          <p role="alert" className="m-4 rounded-[8px] bg-white p-3 text-[13px] text-danger dark:bg-[#202c33]">{errorMessage(latest.error)}</p>
        ) : !messages.length ? (
          <p className="mx-auto mt-10 w-fit rounded-[8px] bg-[#ffeecd] px-3 py-1.5 text-center text-[12.5px] text-[#54656f] dark:bg-[#182229] dark:text-[#ffd279]">{t("No messages yet.")}</p>
        ) : (
          <>
            <div className="grid h-10 place-items-center">
              {loadingOlder ? <span className="size-5 animate-spin rounded-full border-2 border-[#00a884] border-t-transparent" aria-label={t("Loading older messages")} />
                : noMore ? <span className="rounded-[8px] bg-white/80 px-2.5 py-0.5 text-[11.5px] text-[#667781] dark:bg-[#182229] dark:text-[#8696a0]">{t("Start of the messages on this device")}</span> : null}
            </div>
            {days.map((d) => (
              <section key={d.day} aria-label={dayLabel(d.at)}>
                <div className="sticky top-1.5 z-10 my-1.5 flex justify-center">
                  <span className="rounded-[8px] bg-white px-3 py-1 text-[12.5px] text-[#54656f] uppercase shadow-[0_1px_0.5px_rgba(11,20,26,0.13)] dark:bg-[#182229] dark:text-[#8696a0]">{dayLabel(d.at)}</span>
                </div>
                {d.rows.map((r) => (
                  <Bubble key={r.m.id} chatId={chat.id} m={r.m} group={chat.group} first={r.first} last={r.last} flash={flash === r.m.id}
                    quotedName={quotedName(r.m)} onReply={reply} onOpenMedia={openMedia} onJump={jump} />
                ))}
              </section>
            ))}
          </>
        )}
      </div>

      {!atBottom || fresh ? (
        <button type="button" onClick={() => toBottom(true)} aria-label={fresh ? t("{n} new messages, go to the newest", { n: fresh }) : t("Go to the newest message")}
          className="absolute right-4 bottom-[calc(4.75rem+env(safe-area-inset-bottom))] z-20 grid size-11 place-items-center rounded-full bg-white text-[#54656f] shadow-[0_1px_3px_rgba(11,20,26,0.3)] dark:bg-[#202c33] dark:text-[#aebac1]">
          <CaretDownIcon size={20} weight="bold" />
          {fresh ? <span className="absolute -top-1.5 -left-1 grid h-5 min-w-5 place-items-center rounded-full bg-[#25d366] px-1 text-[11px] font-semibold text-white tabular dark:text-[#111b21]">{fresh}</span> : null}
        </button>
      ) : null}

      {dragging ? (
        <div aria-hidden className="pointer-events-none absolute inset-0 z-30 grid place-items-center bg-[#00a884]/15 text-[15px] font-medium text-[#008069] ring-4 ring-[#00a884]/60 ring-inset dark:text-[#25d366]">{t("Drop files to send them")}</div>
      ) : null}

      <Composer ref={composer} chatId={chat.id} chatName={name} replyTo={replyTo} onCancelReply={() => setReplyTo(null)}
        onSent={() => {
          void qc.invalidateQueries({ queryKey: waKeys.messages(chat.id) });
          void qc.invalidateQueries({ queryKey: waKeys.chats });
        }} />

      {viewer ? (
        <MediaViewer chatId={chat.id} m={viewer} title={viewer.from_me ? t("You") : viewer.sender_name || (chat.group ? prettyNumber(numberOf(viewer.sender)) : name)}
          when={`${dayLabel(viewer.at)}, ${time(viewer.at)}`} onClose={() => setViewer(null)} />
      ) : null}
      {info ? <ChatInfo chat={chat} onClose={() => setInfo(false)} /> : null}
      <ResponsiveDialog open={summary !== null} onOpenChange={(o) => !o && setSummary(null)} title={t("Chat summary")}>
        <div className="text-[13.5px]"><Markdown>{summary ?? ""}</Markdown></div>
      </ResponsiveDialog>
    </div>
  );
}
