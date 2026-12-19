/** Pure helpers for the WhatsApp page: day chips, message runs, colours, links, sizes. */
import type { WaMessage } from "./wa";

const DAY = 86_400_000;

function startOfDay(d: Date): number {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
}

/** "today" | "yesterday" | a weekday within the last week | a date: what the chip says. The
 * caller turns it into words (translated). `weekday`/`date` come with the Date to format. */
export type DayKind = { kind: "today" } | { kind: "yesterday" } | { kind: "weekday"; at: Date } | { kind: "date"; at: Date; withYear: boolean };

export function dayKind(iso: string, now: Date = new Date()): DayKind {
  const at = new Date(iso);
  const days = Math.round((startOfDay(now) - startOfDay(at)) / DAY);
  if (days <= 0) return { kind: "today" };
  if (days === 1) return { kind: "yesterday" };
  if (days < 7) return { kind: "weekday", at };
  return { kind: "date", at, withYear: at.getFullYear() !== now.getFullYear() };
}

export interface Run {
  /** The local day ("Fri Dec 19 2026"), for the date chip. */
  day: string;
  /** First message of a new day: show the chip before it. */
  newDay: boolean;
  /** First of a run from the same sender (gets the bubble's tail and, in groups, the name). */
  first: boolean;
  /** Last of its run (a little more room after it). */
  last: boolean;
  m: WaMessage;
}

const RUN_GAP = 5 * 60_000; // a pause this long starts a new run even from the same sender

const who = (m: WaMessage) => (m.from_me ? "me" : m.sender || "?");

/** Messages (oldest first) with what each bubble needs to look like WhatsApp: day chips and
 * runs of messages from the same person. */
export function layout(messages: WaMessage[]): Run[] {
  const out: Run[] = [];
  for (let i = 0; i < messages.length; i++) {
    const m = messages[i]!;
    const prev = messages[i - 1];
    const next = messages[i + 1];
    const day = new Date(m.at).toDateString();
    const newDay = !prev || new Date(prev.at).toDateString() !== day;
    const breakBefore = newDay || !prev || who(prev) !== who(m) || new Date(m.at).getTime() - new Date(prev.at).getTime() > RUN_GAP;
    const breakAfter = !next || new Date(next.at).toDateString() !== day || who(next) !== who(m) || new Date(next.at).getTime() - new Date(m.at).getTime() > RUN_GAP;
    out.push({ day, newDay, first: breakBefore, last: breakAfter, m });
  }
  return out;
}

/** Older and newer pages of a chat as one list: by id, oldest first, the newest copy kept
 * (its ticks change). */
export function mergeMessages(...pages: (WaMessage[] | undefined)[]): WaMessage[] {
  const byId = new Map<string, WaMessage>();
  for (const page of pages) for (const m of page ?? []) byId.set(m.id, m);
  return [...byId.values()].sort((a, b) => (a.at < b.at ? -1 : a.at > b.at ? 1 : 0));
}

// WhatsApp's own palette for group sender names (readable on light and dark bubbles).
const NAME_COLORS = ["#e542a3", "#1f7aec", "#d0661c", "#029d00", "#b4876e", "#7f66ff", "#c0392b", "#00a0b0", "#8b6a00", "#a62c71", "#2e8b57", "#5e5ce6"];
// Avatar backgrounds (initials in white).
const AVATAR_COLORS = ["#25a35a", "#1f7aec", "#d0661c", "#7f66ff", "#e542a3", "#00a0b0", "#c0392b", "#8b6a00", "#5e5ce6", "#2e8b57"];

function hash(s: string): number {
  let h = 0;
  for (let i = 0; i < s.length; i++) h = (Math.imul(h, 31) + s.charCodeAt(i)) | 0;
  return Math.abs(h);
}

export const nameColor = (id: string) => NAME_COLORS[hash(id) % NAME_COLORS.length]!;
export const avatarColor = (id: string) => AVATAR_COLORS[hash(id) % AVATAR_COLORS.length]!;

export type Part = { text: string; href?: string };

const LINK = /\b((?:https?:\/\/|www\.)[^\s<>"']+[^\s<>"'.,;:!?)\]}])/gi;

/** Text with its web links found (shown as links; "www." gets https://). */
export function linkify(text: string): Part[] {
  const out: Part[] = [];
  let last = 0;
  for (const m of text.matchAll(LINK)) {
    const at = m.index ?? 0;
    if (at > last) out.push({ text: text.slice(last, at) });
    const url = m[1]!;
    out.push({ text: url, href: url.toLowerCase().startsWith("www.") ? `https://${url}` : url });
    last = at + url.length;
  }
  if (last < text.length) out.push({ text: text.slice(last) });
  return out;
}

/** "12 KB", "3.4 MB". */
export function formatBytes(n: number | null | undefined): string {
  if (!n || n < 0) return "";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${Math.round(n / 1024)} KB`;
  const mb = n / (1024 * 1024);
  return `${mb < 10 ? mb.toFixed(1) : Math.round(mb)} MB`;
}

/** "0:07", "12:30", "1:02:03". */
export function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds) || seconds < 0) return "";
  const s = Math.round(seconds);
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = String(s % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${sec}` : `${m}:${sec}`;
}

/** A long message is folded after this many characters (or lines), with "Read more". */
export const FOLD_CHARS = 700;
export const FOLD_LINES = 14;

export function isLong(text: string): boolean {
  return text.length > FOLD_CHARS || text.split("\n").length > FOLD_LINES;
}

export function foldText(text: string): string {
  const lines = text.split("\n").slice(0, FOLD_LINES).join("\n");
  return lines.length > FOLD_CHARS ? `${lines.slice(0, FOLD_CHARS).trimEnd()}…` : `${lines.trimEnd()}…`;
}

/** What the attach menu sends a picked file as (the server decides the same way). */
export function sendKind(type: string): "image" | "video" | "document" {
  const t = (type || "").toLowerCase();
  if (["image/jpeg", "image/png", "image/webp", "image/heic", "image/heif"].includes(t)) return "image";
  if (t.startsWith("video/")) return "video";
  return "document";
}

/** Upload limits in bytes (as the server: apps/api/agentic/channels/whatsapp.py). */
export const SEND_LIMIT = { image: 25 * 1024 * 1024, video: 16 * 1024 * 1024, document: 25 * 1024 * 1024 } as const;

/** WAHA's ack (a number or its name) -> 0 pending, 1 sent, 2 delivered, 3 read (or played),
 * -1 failed. */
export function ackLevel(ack: number | string | null | undefined): number {
  if (ack === null || ack === undefined) return 1;
  if (typeof ack === "number") return ack < 0 ? -1 : Math.min(3, ack);
  const names: Record<string, number> = { ERROR: -1, PENDING: 0, SERVER: 1, DEVICE: 2, READ: 3, PLAYED: 3 };
  return names[ack.toUpperCase()] ?? 1;
}
