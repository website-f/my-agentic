/** One WhatsApp message: the bubble (green mine on the right, theirs on the left, WhatsApp's
 * own light and dark colours), the group sender's name, a quoted reply, photos, videos, voice
 * notes, documents, stickers and places, links, long texts folded, time and ticks inside.
 * Swipe right (touch) or the hover arrow (mouse) replies. */
import {
  ArrowBendUpLeftIcon,
  CheckIcon,
  ChecksIcon,
  ClockIcon,
  DownloadSimpleIcon,
  FileIcon,
  FilePdfIcon,
  FileTextIcon,
  FileXlsIcon,
  ImageBrokenIcon,
  MapPinIcon,
  MicrophoneIcon,
  PlayIcon,
  WarningCircleIcon,
} from "@phosphor-icons/react";
import { memo, useRef, useState, type PointerEvent } from "react";

import { locale, useT } from "@/i18n";
import { cn } from "@/lib/utils";
import { mediaUrl, numberOf, prettyNumber, type WaMessage } from "@/lib/wa";
import { ackLevel, foldText, formatBytes, formatDuration, isLong, linkify, nameColor } from "@/lib/wa-ui";

export const time = (iso: string) => new Date(iso).toLocaleTimeString(locale(), { hour: "2-digit", minute: "2-digit" });

// WhatsApp's colours (light / dark).
export const BUBBLE_MINE = "bg-[#d9fdd3] text-[#111b21] dark:bg-[#005c4b] dark:text-[#e9edef]";
export const BUBBLE_THEIRS = "bg-white text-[#111b21] dark:bg-[#202c33] dark:text-[#e9edef]";
const TAIL_MINE = "text-[#d9fdd3] dark:text-[#005c4b]";
const TAIL_THEIRS = "text-white dark:text-[#202c33]";
const META = "text-[#667781] dark:text-[#e9edef]/60";

export function Ticks({ ack, className }: { ack: WaMessage["ack"]; className?: string }) {
  const t = useT();
  const level = ackLevel(ack);
  if (level < 0) return <WarningCircleIcon size={14} weight="fill" className={cn("text-danger", className)} aria-label={t("Not sent")} />;
  if (level === 0) return <ClockIcon size={12} className={className} aria-label={t("Sending")} />;
  if (level === 1) return <CheckIcon size={14} weight="bold" className={className} aria-label={t("Sent")} />;
  return <ChecksIcon size={15} weight="bold" className={cn(level >= 3 && "text-[#53bdeb]", className)} aria-label={level >= 3 ? t("Read") : t("Delivered")} />;
}

function Linked({ text }: { text: string }) {
  return (
    <>
      {linkify(text).map((p, i) =>
        p.href ? (
          <a key={i} href={p.href} target="_blank" rel="noreferrer noopener" className="break-all text-[#027eb5] underline-offset-2 hover:underline dark:text-[#53bdeb]">{p.text}</a>
        ) : (
          <span key={i}>{p.text}</span>
        ),
      )}
    </>
  );
}

function DocIcon({ mime, name }: { mime: string; name: string }) {
  const n = name.toLowerCase();
  if (mime === "application/pdf" || n.endsWith(".pdf")) return <FilePdfIcon size={30} weight="fill" className="text-[#e5484d]" />;
  if (/sheet|excel|csv/.test(mime) || /\.(xlsx?|csv)$/.test(n)) return <FileXlsIcon size={30} weight="fill" className="text-[#1d8b4f]" />;
  if (/word|text/.test(mime) || /\.(docx?|txt|rtf)$/.test(n)) return <FileTextIcon size={30} weight="fill" className="text-[#2f6db5]" />;
  return <FileIcon size={30} weight="fill" className="text-[#8696a0]" />;
}

function extOf(name: string, mime: string): string {
  const m = name.match(/\.([A-Za-z0-9]{1,6})$/);
  if (m) return m[1]!.toUpperCase();
  const sub = mime.split("/")[1] ?? "";
  return sub.split(/[.+-]/).pop()?.toUpperCase().slice(0, 6) ?? "";
}

/** The media inside a bubble. `onOpen` shows a photo or video full screen. */
function Media({ chatId, m, onOpen, bare }: { chatId: string; m: WaMessage; onOpen: () => void; bare: boolean }) {
  const t = useT();
  const md = m.media!;
  const kind = md.kind ?? (md.mimetype.startsWith("image/") ? "image" : md.mimetype.startsWith("video/") ? "video" : md.mimetype.startsWith("audio/") ? "audio" : "document");
  const [broken, setBroken] = useState(false);
  const src = mediaUrl(chatId, m.id);
  // The shape the photo will have, so the list does not jump when it loads.
  const ratio = md.width && md.height ? Math.min(1.6, Math.max(0.55, md.height / md.width)) : 0.75;

  if (kind === "sticker") {
    return broken ? <ImageBrokenIcon size={48} className="text-muted" /> : (
      <img src={src} alt={t("Sticker")} loading="lazy" onError={() => setBroken(true)} className="size-36 object-contain" />
    );
  }
  if (kind === "image" || kind === "video") {
    return (
      <button type="button" onClick={onOpen} aria-label={kind === "video" ? t("Play video") : t("Open photo")}
        className={cn("relative block w-[min(18rem,68vw)] overflow-hidden bg-black/10 dark:bg-white/5", bare ? "rounded-[6px]" : "mb-1 rounded-[6px]")}
        style={{ aspectRatio: `1 / ${ratio}`, backgroundImage: md.thumb ? `url(${md.thumb})` : undefined, backgroundSize: "cover", backgroundPosition: "center" }}>
        {kind === "image" && !broken ? (
          <img src={src} alt="" loading="lazy" decoding="async" onError={() => setBroken(true)} className="absolute inset-0 size-full object-cover" />
        ) : null}
        {kind === "image" && broken ? (
          <span className="absolute inset-0 grid place-items-center text-[12px] text-white drop-shadow"><span className="grid justify-items-center gap-1"><ImageBrokenIcon size={28} />{t("Photo not available")}</span></span>
        ) : null}
        {kind === "video" ? (
          <>
            <span className="absolute inset-0 grid place-items-center"><span className="grid size-13 place-items-center rounded-full bg-black/55 text-white"><PlayIcon size={24} weight="fill" /></span></span>
            {md.seconds ? <span className="absolute bottom-1.5 left-2 rounded bg-black/40 px-1 text-[11px] font-medium text-white tabular">{formatDuration(md.seconds)}</span> : null}
          </>
        ) : null}
      </button>
    );
  }
  if (kind === "audio" || kind === "voice") {
    return (
      <div className="mb-1 flex w-[min(17rem,66vw)] items-center gap-2">
        <span className={cn("grid size-9 shrink-0 place-items-center rounded-full text-white", kind === "voice" ? "bg-[#25d366]" : "bg-[#f59e0b]")}><MicrophoneIcon size={18} weight="fill" /></span>
        <audio controls preload="none" src={src} className="h-9 min-w-0 flex-1" aria-label={kind === "voice" ? t("Voice message") : t("Audio")} />
      </div>
    );
  }
  if (kind === "location") {
    const href = md.lat && md.lng ? `https://www.google.com/maps?q=${md.lat},${md.lng}` : null;
    return (
      <a href={href ?? undefined} target="_blank" rel="noreferrer noopener" className="mb-1 flex w-[min(17rem,66vw)] items-center gap-3 rounded-[6px] bg-black/5 p-2.5 dark:bg-white/5">
        <MapPinIcon size={28} weight="fill" className="shrink-0 text-[#e5484d]" />
        <span className="min-w-0 text-[13px]"><span className="block truncate font-medium">{md.filename || t("Location")}</span>{href ? <span className={cn("text-[11.5px]", META)}>{t("Open in Maps")}</span> : null}</span>
      </a>
    );
  }
  const name = md.filename || t("Document");
  const facts = [md.pages ? t("{n} pages", { n: md.pages }) : "", formatBytes(md.size), extOf(name, md.mimetype)].filter(Boolean).join(" · ");
  return (
    <div className="mb-1 flex w-[min(17rem,66vw)] items-center gap-2.5 rounded-[6px] bg-black/5 p-2.5 dark:bg-white/5">
      <DocIcon mime={md.mimetype} name={name} />
      <a href={src} target="_blank" rel="noreferrer noopener" className="min-w-0 flex-1">
        <span className="line-clamp-2 text-[13.5px] break-words">{name}</span>
        {facts ? <span className={cn("block text-[11.5px]", META)}>{facts}</span> : null}
      </a>
      <a href={mediaUrl(chatId, m.id, true)} aria-label={t("Download {name}", { name })} title={t("Download")}
        className={cn("grid size-9 shrink-0 place-items-center rounded-full border border-current/30", META)}>
        <DownloadSimpleIcon size={17} />
      </a>
    </div>
  );
}

interface BubbleProps {
  chatId: string;
  m: WaMessage;
  group: boolean;
  first: boolean;
  last: boolean;
  flash: boolean;
  /** The quoted message's author, as the chat shows it. */
  quotedName: string | null;
  onReply: (m: WaMessage) => void;
  onOpenMedia: (m: WaMessage) => void;
  onJump: (id: string) => void;
}

export const Bubble = memo(function Bubble({ chatId, m, group, first, last, flash, quotedName, onReply, onOpenMedia, onJump }: BubbleProps) {
  const t = useT();
  const mine = m.from_me;
  const [open, setOpen] = useState(false);
  const [dx, setDx] = useState(0);
  const drag = useRef<{ x: number; y: number; on: boolean } | null>(null);
  const kind = m.media?.kind;
  const sticker = kind === "sticker";
  const visual = kind === "image" || kind === "video";
  const bareMedia = visual && !m.text; // the time sits on the photo itself
  const long = isLong(m.text);
  const body = long && !open ? foldText(m.text) : m.text;
  const who = m.sender_name || prettyNumber(numberOf(m.sender));

  const down = (e: PointerEvent) => {
    if (e.pointerType !== "touch") return;
    drag.current = { x: e.clientX, y: e.clientY, on: false };
  };
  const move = (e: PointerEvent) => {
    const d = drag.current;
    if (!d) return;
    const x = e.clientX - d.x;
    const y = e.clientY - d.y;
    if (!d.on) {
      if (Math.abs(y) > 10 && Math.abs(y) > Math.abs(x)) {
        drag.current = null; // a scroll, not a swipe
        return;
      }
      if (x > 10) d.on = true;
    }
    if (d.on) setDx(Math.max(0, Math.min(80, x)));
  };
  const up = () => {
    if (drag.current?.on && dx > 56) onReply(m);
    drag.current = null;
    setDx(0);
  };

  const meta = (
    <span className={cn("inline-flex items-center gap-1 text-[11px] leading-none whitespace-nowrap", bareMedia || sticker ? "rounded-full bg-black/40 px-1.5 py-1 text-white" : META)}>
      {m.ai ? <span className="rounded-full bg-[#25d366]/20 px-1 py-px text-[9.5px] font-bold tracking-wide text-[#128c4a] dark:text-[#25d366]">AI</span> : null}
      <time dateTime={m.at}>{time(m.at)}</time>
      {mine ? <Ticks ack={m.ack} className={bareMedia || sticker ? "text-white" : undefined} /> : null}
    </span>
  );

  return (
    <div data-mid={m.id} className={cn("group/msg relative flex min-w-0 touch-pan-y px-[4%] sm:px-[6%]", mine ? "justify-end" : "justify-start", first ? "mt-2" : "mt-0.5", last && "mb-0.5")}
      onPointerDown={down} onPointerMove={move} onPointerUp={up} onPointerCancel={up}>
      {dx > 0 ? (
        <span aria-hidden className="absolute top-1/2 left-2 grid size-8 -translate-y-1/2 place-items-center rounded-full bg-surface/90 text-muted shadow-sm" style={{ opacity: Math.min(1, dx / 56) }}>
          <ArrowBendUpLeftIcon size={16} />
        </span>
      ) : null}
      <div className={cn("relative max-w-[min(85%,34rem)] min-w-0 transition-transform", dx === 0 && "duration-200")} style={{ transform: dx ? `translateX(${dx}px)` : undefined }}>
        {first && !sticker ? (
          <svg aria-hidden viewBox="0 0 8 13" width="8" height="13" className={cn("absolute top-0", mine ? "-right-2 " + TAIL_MINE : "-left-2 -scale-x-100 " + TAIL_THEIRS)}>
            <path fill="currentColor" d="M5.188 1H0v11.193l6.467-8.625C7.526 2.156 6.958 1 5.188 1z" />
          </svg>
        ) : null}
        <div className={cn(
          "relative min-w-0 text-[14.2px] leading-[1.4] shadow-[0_1px_0.5px_rgba(11,20,26,0.13)]",
          sticker ? "bg-transparent shadow-none" : mine ? BUBBLE_MINE : BUBBLE_THEIRS,
          sticker ? "" : visual ? "rounded-[7.5px] p-[3px]" : "rounded-[7.5px] px-[7px] pt-[6px] pb-[8px]",
          first && !sticker && (mine ? "rounded-tr-none" : "rounded-tl-none"),
          flash && "ring-2 ring-[#25d366]/70",
        )}>
          {group && !mine && first && !sticker ? (
            <p className={cn("truncate text-[12.8px] font-medium", visual && "px-1 pt-0.5")} style={{ color: nameColor(m.sender) }}>{who}</p>
          ) : null}
          {m.reply_to ? (
            <button type="button" onClick={() => onJump(m.reply_to!.id)}
              className={cn("mb-1 flex w-full min-w-0 overflow-hidden rounded-[6px] bg-black/5 text-left text-[12.8px] dark:bg-black/20", visual && "mt-0.5")}>
              <span className="w-1 shrink-0" style={{ background: quotedName ? nameColor(m.reply_to.sender || quotedName) : "#25d366" }} />
              <span className="min-w-0 px-2 py-1">
                <span className="block truncate font-medium" style={{ color: nameColor(m.reply_to.sender || quotedName || "") }}>{quotedName || t("Message")}</span>
                <span className={cn("line-clamp-2 break-words", META)}>{m.reply_to.text || t("Media")}</span>
              </span>
            </button>
          ) : null}
          {m.media ? <Media chatId={chatId} m={m} bare={bareMedia} onOpen={() => onOpenMedia(m)} /> : null}
          {m.text ? (
            <div className={cn("break-words whitespace-pre-wrap", visual && "px-1 pb-0.5")}>
              <Linked text={body} />
              {long ? (
                <button type="button" onClick={() => setOpen(!open)} className="ml-1 font-medium text-[#027eb5] dark:text-[#53bdeb]">
                  {open ? t("Show less") : t("Read more")}
                </button>
              ) : null}
              {/* room for the time on the last line, like WhatsApp */}
              <span aria-hidden className={cn("inline-block", m.ai ? "w-[5.6rem]" : mine ? "w-[4.4rem]" : "w-[3.3rem]")} />
            </div>
          ) : m.media && !visual && !sticker ? <span aria-hidden className="block h-3.5" /> : null}
          <span className={cn("absolute", bareMedia || sticker ? "right-2 bottom-2" : "right-[7px] bottom-[5px]")}>{meta}</span>
        </div>
        <button type="button" onClick={() => onReply(m)} aria-label={t("Reply to this message")} title={t("Reply")}
          className={cn("absolute top-1/2 grid size-7 -translate-y-1/2 place-items-center rounded-full bg-surface text-muted opacity-0 shadow-sm transition-opacity group-hover/msg:opacity-100 focus-visible:opacity-100 pointer-coarse:hidden",
            mine ? "-left-9" : "-right-9")}>
          <ArrowBendUpLeftIcon size={14} />
        </button>
      </div>
    </div>
  );
});
