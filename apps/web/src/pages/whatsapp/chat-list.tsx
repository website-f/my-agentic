/** The chat list, like WhatsApp's: search, All / Unread / Groups, rows with a coloured
 * avatar, the name, the last message (ticks, "Photo", "Voice message"), its time, the unread
 * count, pinned and AI-off markers. Full screen on a phone; the left pane on a computer. */
import {
  CameraIcon,
  DotsThreeVerticalIcon,
  FileIcon,
  MapPinIcon,
  MicrophoneIcon,
  PushPinIcon,
  RobotIcon,
  StickerIcon,
  UsersThreeIcon,
  VideoCameraIcon,
  WarningIcon,
  WhatsappLogoIcon,
  WifiSlashIcon,
} from "@phosphor-icons/react";
import { memo, useMemo, useState, type ReactNode } from "react";

import { Menu, MenuContent, MenuItem, MenuTrigger } from "@/components/ui/menu";
import { Skeleton } from "@/components/ui/skeleton";
import { locale, useT } from "@/i18n";
import { errorMessage } from "@/lib/api";
import { cn, initials } from "@/lib/utils";
import { numberOf, prettyNumber, type WaChat, type WaStatus } from "@/lib/wa";
import { avatarColor, dayKind } from "@/lib/wa-ui";

import { time, Ticks } from "./bubble";

export function Avatar({ chat, size = 48 }: { chat: Pick<WaChat, "id" | "name" | "picture" | "group">; size?: number }) {
  const [broken, setBroken] = useState(false);
  if (chat.picture && !broken) {
    return <img src={chat.picture} alt="" width={size} height={size} loading="lazy" onError={() => setBroken(true)} className="shrink-0 rounded-full object-cover" style={{ width: size, height: size }} />;
  }
  const name = chat.name?.trim() || numberOf(chat.id);
  const digits = /^\+?\d[\d\s-]+$/.test(name);
  return (
    <span aria-hidden className="grid shrink-0 place-items-center rounded-full font-semibold text-white select-none"
      style={{ width: size, height: size, background: avatarColor(chat.id), fontSize: Math.round(size * 0.36) }}>
      {chat.group ? <UsersThreeIcon size={Math.round(size * 0.5)} weight="fill" /> : digits ? <WhatsappLogoIcon size={Math.round(size * 0.5)} weight="fill" /> : initials(name).slice(0, 2)}
    </span>
  );
}

/** The time a chat row shows: the time today, "Yesterday", a weekday this week, else a date. */
export function useWhen() {
  const t = useT();
  return (iso: string) => {
    const d = dayKind(iso);
    if (d.kind === "today") return time(iso);
    if (d.kind === "yesterday") return t("Yesterday");
    if (d.kind === "weekday") return d.at.toLocaleDateString(locale(), { weekday: "long" });
    return d.at.toLocaleDateString(locale(), { day: "numeric", month: "numeric", year: d.withYear ? "2-digit" : undefined });
  };
}

function LastLine({ chat }: { chat: WaChat }) {
  const t = useT();
  const last = chat.last;
  if (!last) return <span />;
  const kinds: Record<string, [ReactNode, string]> = {
    image: [<CameraIcon key="i" size={15} weight="fill" />, t("Photo")],
    video: [<VideoCameraIcon key="i" size={15} weight="fill" />, t("Video")],
    voice: [<MicrophoneIcon key="i" size={15} weight="fill" />, t("Voice message")],
    audio: [<MicrophoneIcon key="i" size={15} weight="fill" />, t("Audio")],
    document: [<FileIcon key="i" size={15} weight="fill" />, t("Document")],
    sticker: [<StickerIcon key="i" size={15} weight="fill" />, t("Sticker")],
    location: [<MapPinIcon key="i" size={15} weight="fill" />, t("Location")],
  };
  const k = last.kind ? kinds[last.kind] : last.media ? kinds.document : undefined;
  return (
    <span className="flex min-w-0 flex-1 items-center gap-1 text-[13.5px] text-[#667781] dark:text-[#8696a0]">
      {last.from_me ? <Ticks ack={last.ack ?? 1} className="shrink-0" /> : null}
      {k ? <span className="shrink-0">{k[0]}</span> : null}
      <span className="min-w-0 truncate">{last.text || (k ? k[1] : "")}</span>
    </span>
  );
}

const ChatRow = memo(function ChatRow({ chat, active, onOpen, when }: { chat: WaChat; active: boolean; onOpen: (id: string) => void; when: (iso: string) => string }) {
  const t = useT();
  return (
    <button type="button" onClick={() => onOpen(chat.id)} aria-current={active ? "true" : undefined}
      className={cn("flex w-full min-w-0 items-center gap-3 pl-3 text-left transition-colors", active ? "bg-[#f0f2f5] dark:bg-[#2a3942]" : "hover:bg-[#f5f6f6] active:bg-[#f0f2f5] dark:hover:bg-[#202c33]")}>
      <Avatar chat={chat} />
      <span className="grid min-w-0 flex-1 gap-0.5 border-b border-[#e9edef] py-3 pr-3 dark:border-[#222d34]">
        <span className="flex min-w-0 items-baseline gap-2">
          <span className="min-w-0 flex-1 truncate text-[16px] text-[#111b21] dark:text-[#e9edef]">{chat.name || prettyNumber(numberOf(chat.id))}</span>
          {chat.last?.at ? <time className={cn("shrink-0 text-[12px] tabular", chat.unread ? "font-medium text-[#1fa855] dark:text-[#25d366]" : "text-[#667781] dark:text-[#8696a0]")}>{when(chat.last.at)}</time> : null}
        </span>
        <span className="flex min-w-0 items-center gap-1.5">
          <LastLine chat={chat} />
          {chat.ai === "off" ? <span title={t("AI off in this chat")} className="shrink-0 text-[#8696a0]"><RobotIcon size={15} /><span className="sr-only">{t("AI off in this chat")}</span></span> : null}
          {chat.pinned ? <span title={t("Pinned")} className="shrink-0 text-[#8696a0]"><PushPinIcon size={15} weight="fill" /><span className="sr-only">{t("Pinned")}</span></span> : null}
          {chat.unread ? (
            <span className="grid h-5 min-w-5 shrink-0 place-items-center rounded-full bg-[#25d366] px-1.5 text-[11.5px] font-semibold text-white tabular dark:text-[#111b21]">
              {chat.unread > 999 ? "999+" : chat.unread}<span className="sr-only"> {t("unread")}</span>
            </span>
          ) : null}
        </span>
      </span>
    </button>
  );
});

type Filter = "all" | "unread" | "groups";

export function ChatList({ wa, chats, loading, error, open, onOpen, onSession, onPeople, className }: {
  wa: WaStatus;
  chats: WaChat[];
  loading: boolean;
  error: unknown;
  open: string | undefined;
  onOpen: (id: string) => void;
  onSession: () => void;
  onPeople: () => void;
  className?: string;
}) {
  const t = useT();
  const when = useWhen();
  const [q, setQ] = useState("");
  const [filter, setFilter] = useState<Filter>("all");
  const list = useMemo(() => {
    const needle = q.trim().toLowerCase();
    let rows = chats;
    if (filter === "unread") rows = rows.filter((c) => c.unread > 0);
    if (filter === "groups") rows = rows.filter((c) => c.group);
    if (needle) rows = rows.filter((c) => `${c.name} ${numberOf(c.id)}`.toLowerCase().includes(needle));
    // Pinned chats first, as on the phone.
    return [...rows.filter((c) => c.pinned), ...rows.filter((c) => !c.pinned)];
  }, [chats, q, filter]);
  const trouble = wa.gateway?.outdated || wa.watch?.told === "trouble";
  const me = wa.me?.pushName || prettyNumber(numberOf(wa.me?.id ?? ""));

  return (
    <section aria-label={t("Chats")} className={cn("min-w-0 flex-col bg-white dark:bg-[#111b21]", className)}>
      <div className="flex shrink-0 items-center gap-2 px-4 pt-3 pb-1">
        <div className="min-w-0 flex-1">
          <h1 className="text-[22px] leading-7 font-bold text-[#00a884] dark:text-[#e9edef]">{t("WhatsApp")}</h1>
          {me ? <p className="truncate text-[12px] text-[#667781] dark:text-[#8696a0]">{me}</p> : null}
        </div>
        <Menu>
          <MenuTrigger asChild>
            <button type="button" aria-label={t("More options")} className="grid size-10 place-items-center rounded-full text-[#54656f] hover:bg-black/5 dark:text-[#aebac1] dark:hover:bg-white/5"><DotsThreeVerticalIcon size={22} weight="bold" /></button>
          </MenuTrigger>
          <MenuContent>
            <MenuItem icon={<UsersThreeIcon />} onSelect={onPeople}>{t("People with access")}</MenuItem>
            <MenuItem icon={<WhatsappLogoIcon />} onSelect={onSession}>{t("Connection")}</MenuItem>
          </MenuContent>
        </Menu>
      </div>
      {trouble ? (
        <button type="button" onClick={onSession} className="mx-3 mb-1 flex items-start gap-2 rounded-[10px] bg-[#fff7e5] px-3 py-2 text-left text-[12.5px] text-[#7a5a00] dark:bg-[#3b2f12] dark:text-[#f5d27a]">
          <WarningIcon size={16} weight="fill" className="mt-px shrink-0" />
          <span className="min-w-0">{wa.gateway?.outdated ? t("The WhatsApp gateway is out of date. Tap to see how to update it.") : t("WhatsApp had trouble connecting. Tap for details.")}</span>
        </button>
      ) : null}
      {wa.status !== "WORKING" ? (
        <button type="button" onClick={onSession} className="mx-3 mb-1 flex items-center gap-2 rounded-[10px] bg-[#fde8e8] px-3 py-2 text-left text-[12.5px] text-[#9b1c1c] dark:bg-[#3b1616] dark:text-[#f8b4b4]">
          <WifiSlashIcon size={16} className="shrink-0" /> <span className="min-w-0">{t("Not connected. Tap to reconnect.")}</span>
        </button>
      ) : null}
      <div className="shrink-0 px-3 py-1.5">
        <label className="flex h-10 items-center gap-2 rounded-[20px] bg-[#f0f2f5] px-4 text-[#54656f] dark:bg-[#202c33] dark:text-[#8696a0]">
          <svg aria-hidden viewBox="0 0 24 24" width="18" height="18" className="shrink-0"><path fill="currentColor" d="M15.009 13.805h-.636l-.22-.219a5.184 5.184 0 0 0 1.256-3.386 5.207 5.207 0 1 0-5.207 5.208 5.183 5.183 0 0 0 3.385-1.255l.221.22v.635l4.004 3.999 1.194-1.195-3.997-4.007zm-4.808 0a3.605 3.605 0 1 1 0-7.21 3.605 3.605 0 0 1 0 7.21z" /></svg>
          <input value={q} onChange={(e) => setQ(e.target.value)} type="search" placeholder={t("Search")} aria-label={t("Search chats")}
            className="h-full min-w-0 flex-1 bg-transparent text-[15px] text-[#111b21] placeholder:text-[#667781] focus:outline-none dark:text-[#e9edef] dark:placeholder:text-[#8696a0]" />
        </label>
      </div>
      <div role="group" aria-label={t("Show")} className="flex shrink-0 gap-2 overflow-x-auto px-3 pt-1 pb-2">
        {([["all", t("All")], ["unread", t("Unread")], ["groups", t("Groups")]] as [Filter, string][]).map(([v, label]) => (
          <button key={v} type="button" aria-pressed={filter === v} onClick={() => setFilter(v)}
            className={cn("h-8 shrink-0 rounded-full px-3.5 text-[14px] transition-colors",
              filter === v ? "bg-[#d9fdd3] text-[#008069] dark:bg-[#0a332c] dark:text-[#25d366]" : "bg-[#f0f2f5] text-[#54656f] hover:bg-[#e9edef] dark:bg-[#202c33] dark:text-[#8696a0]")}>
            {label}
          </button>
        ))}
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain">
        {loading ? (
          <div className="grid gap-1 p-3">{[0, 1, 2, 3, 4, 5, 6].map((i) => <div key={i} className="flex items-center gap-3"><Skeleton className="size-12 rounded-full" /><Skeleton className="h-10 flex-1" /></div>)}</div>
        ) : error ? (
          <p role="alert" className="p-4 text-[13px] text-danger">{errorMessage(error)}</p>
        ) : !list.length ? (
          <p className="p-8 text-center text-[13.5px] text-muted">{q || filter !== "all" ? t("No chat matches.") : t("No chats yet.")}</p>
        ) : (
          <ul>
            {list.map((c) => <li key={c.id}><ChatRow chat={c} active={c.id === open} onOpen={onOpen} when={when} /></li>)}
          </ul>
        )}
      </div>
    </section>
  );
}
