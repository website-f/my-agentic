/** The message box, pinned to the bottom like WhatsApp: a growing text box, the paperclip
 * (Photos & videos, Camera, Document), the AI draft button and the round Send button. Picked
 * files open a preview first, with a caption each and the upload's progress. Pasting or
 * dropping files works too. Enter sends on a computer; Shift+Enter starts a new line. */
import {
  CameraIcon,
  FileIcon,
  ImagesIcon,
  PaperclipIcon,
  PaperPlaneRightIcon,
  PlusIcon,
  SparkleIcon,
  VideoCameraIcon,
  XIcon,
} from "@phosphor-icons/react";
import { useMutation } from "@tanstack/react-query";
import { forwardRef, useEffect, useImperativeHandle, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { toast } from "sonner";

import { Menu, MenuContent, MenuItem, MenuTrigger } from "@/components/ui/menu";
import { useT } from "@/i18n";
import { errorMessage } from "@/lib/api";
import { useBackClose } from "@/lib/back-close";
import { useMedia } from "@/lib/use-media";
import { cn } from "@/lib/utils";
import { chatAi, numberOf, prettyNumber, sendMedia, sendWa, type WaMessage } from "@/lib/wa";
import { formatBytes, SEND_LIMIT, sendKind } from "@/lib/wa-ui";

export interface ComposerHandle {
  /** Files from a drop on the chat, or a paste. */
  addFiles: (files: File[]) => void;
  focus: () => void;
}

interface Pick {
  file: File;
  url: string;
  kind: "image" | "video" | "document";
  caption: string;
}

export const Composer = forwardRef<ComposerHandle, {
  chatId: string;
  chatName: string;
  replyTo: WaMessage | null;
  onCancelReply: () => void;
  onSent: () => void;
}>(function Composer({ chatId, chatName, replyTo, onCancelReply, onSent }, ref) {
  const t = useT();
  const desktop = useMedia("(pointer: fine)");
  const [text, setText] = useState("");
  const [picks, setPicks] = useState<Pick[]>([]);
  const box = useRef<HTMLTextAreaElement>(null);
  const photos = useRef<HTMLInputElement>(null);
  const camera = useRef<HTMLInputElement>(null);
  const docs = useRef<HTMLInputElement>(null);

  const add = (files: File[], asDocument = false) => {
    const ok: Pick[] = [];
    for (const f of files) {
      const kind = asDocument ? "document" : sendKind(f.type);
      if (f.size > SEND_LIMIT[kind]) {
        toast.error(t("{name} is too large to send on WhatsApp (up to {mb} MB).", { name: f.name, mb: Math.round(SEND_LIMIT[kind] / 1024 / 1024) }));
        continue;
      }
      ok.push({ file: f, url: kind === "document" ? "" : URL.createObjectURL(f), kind, caption: "" });
    }
    if (ok.length) setPicks((p) => [...p, ...ok].slice(0, 30));
  };
  useImperativeHandle(ref, () => ({ addFiles: (f) => add(f), focus: () => box.current?.focus() }));

  // (A new chat starts empty: the conversation, and so this box, is keyed by the chat.)
  useEffect(() => {
    if (replyTo) box.current?.focus();
  }, [replyTo]);

  const send = useMutation({
    mutationFn: () => sendWa(chatId, text.trim(), replyTo?.id),
    onSuccess: () => {
      setText("");
      onCancelReply();
      onSent();
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const draft = useMutation({
    mutationFn: () => chatAi(chatId, "draft", text.trim(), chatName),
    onSuccess: (r) => {
      setText(r.text);
      box.current?.focus();
    },
    onError: (e) => toast.error(errorMessage(e)),
  });
  const submit = () => {
    if (text.trim() && !send.isPending) send.mutate();
  };

  const pickInput = (input: HTMLInputElement | null, asDocument = false) => {
    if (!input) return;
    input.onchange = () => {
      add([...(input.files ?? [])], asDocument);
      input.value = "";
    };
    input.click();
  };

  return (
    <div className="shrink-0 bg-[#f0f2f5] px-2 pt-1.5 pb-[max(0.375rem,env(safe-area-inset-bottom))] dark:bg-[#202c33] sm:px-3">
      {replyTo ? (
        <div className="mb-1.5 flex min-w-0 items-stretch gap-2 overflow-hidden rounded-[8px] bg-white dark:bg-[#111b21]">
          <span className="w-1 shrink-0 bg-[#25d366]" />
          <span className="min-w-0 flex-1 py-1.5 text-[13px]">
            <span className="block font-medium text-[#128c4a] dark:text-[#25d366]">{replyTo.from_me ? t("You") : replyTo.sender_name || prettyNumber(numberOf(replyTo.sender))}</span>
            <span className="line-clamp-2 text-muted">{replyTo.text || t("Media")}</span>
          </span>
          <button type="button" onClick={onCancelReply} aria-label={t("Cancel reply")} className="grid w-10 shrink-0 place-items-center text-muted hover:text-fg"><XIcon size={16} /></button>
        </div>
      ) : null}
      <form className="flex min-w-0 items-end gap-1.5" onSubmit={(e) => { e.preventDefault(); submit(); }}>
        <div className="flex min-w-0 flex-1 items-end rounded-[22px] bg-white px-1 dark:bg-[#2a3942]">
          <Menu>
            <MenuTrigger asChild>
              <button type="button" aria-label={t("Attach")} title={t("Attach")} className="grid size-10 shrink-0 place-items-center rounded-full text-[#54656f] hover:bg-black/5 dark:text-[#aebac1] dark:hover:bg-white/5">
                <PaperclipIcon size={21} className="-rotate-45" />
              </button>
            </MenuTrigger>
            <MenuContent align="start" side="top" className="min-w-56">
              <MenuItem icon={<ImagesIcon className="text-[#007bfc]" weight="fill" />} onSelect={() => pickInput(photos.current)}>{t("Photos & videos")}</MenuItem>
              <MenuItem icon={<CameraIcon className="text-[#ff2e74]" weight="fill" />} onSelect={() => pickInput(camera.current)}>{t("Camera")}</MenuItem>
              <MenuItem icon={<FileIcon className="text-[#7f66ff]" weight="fill" />} onSelect={() => pickInput(docs.current, true)}>{t("Document")}</MenuItem>
            </MenuContent>
          </Menu>
          <textarea ref={box} value={text} rows={1} maxLength={4000}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing && desktop) {
                e.preventDefault();
                submit();
              }
            }}
            onPaste={(e) => {
              const files = [...e.clipboardData.files];
              if (files.length) {
                e.preventDefault();
                add(files);
              }
            }}
            enterKeyHint={desktop ? "send" : "enter"}
            placeholder={t("Message")} aria-label={t("Message")}
            className="max-h-36 min-h-10 min-w-0 flex-1 resize-none bg-transparent px-1.5 py-2.5 text-[15px] leading-5 text-[#111b21] [field-sizing:content] placeholder:text-[#667781] focus:outline-none dark:text-[#e9edef] dark:placeholder:text-[#8696a0]" />
          <button type="button" onClick={() => draft.mutate()} disabled={draft.isPending}
            aria-label={t("Draft reply with AI")} title={t("Draft reply with AI (type what you want to say first, if you like)")}
            className={cn("grid size-10 shrink-0 place-items-center rounded-full text-[#54656f] hover:bg-black/5 dark:text-[#aebac1] dark:hover:bg-white/5", draft.isPending && "animate-pulse")}>
            <SparkleIcon size={20} />
          </button>
          {!text.trim() ? (
            <button type="button" onClick={() => pickInput(camera.current)} aria-label={t("Camera")} title={t("Camera")}
              className="grid size-10 shrink-0 place-items-center rounded-full text-[#54656f] hover:bg-black/5 dark:text-[#aebac1] dark:hover:bg-white/5 pointer-fine:hidden">
              <CameraIcon size={21} />
            </button>
          ) : null}
        </div>
        <button type="submit" disabled={!text.trim() || send.isPending} aria-label={t("Send")}
          className="grid size-11 shrink-0 place-items-center rounded-full bg-[#00a884] text-white shadow-sm transition-[opacity,transform] active:scale-95 disabled:opacity-60">
          <PaperPlaneRightIcon size={20} weight="fill" className={send.isPending ? "animate-pulse" : undefined} />
        </button>
      </form>
      <input ref={photos} type="file" accept="image/*,video/*" multiple hidden />
      <input ref={camera} type="file" accept="image/*,video/*" capture="environment" hidden />
      <input ref={docs} type="file" multiple hidden />
      {picks.length ? (
        <Preview chatId={chatId} chatName={chatName} picks={picks} setPicks={setPicks} replyTo={replyTo}
          onDone={() => { onCancelReply(); onSent(); }} onAddMore={() => pickInput(photos.current)} />
      ) : null}
    </div>
  );
});

function Preview({ chatId, chatName, picks, setPicks, replyTo, onDone, onAddMore }: {
  chatId: string; chatName: string; picks: Pick[]; setPicks: (f: (p: Pick[]) => Pick[]) => void;
  replyTo: WaMessage | null; onDone: () => void; onAddMore: () => void;
}) {
  const t = useT();
  const [at, setAt] = useState(0);
  const [sending, setSending] = useState<{ i: number; p: number } | null>(null);
  const abort = useRef<AbortController | null>(null);
  const cur = picks[Math.min(at, picks.length - 1)]!;
  const close = () => {
    abort.current?.abort();
    setPicks((p) => {
      p.forEach((x) => x.url && URL.revokeObjectURL(x.url));
      return [];
    });
  };
  useBackClose(true, () => { if (!sending) close(); });

  const remove = (i: number) => {
    setPicks((p) => {
      const x = p[i];
      if (x?.url) URL.revokeObjectURL(x.url);
      return p.filter((_, j) => j !== i);
    });
    setAt((a) => Math.max(0, a >= i ? a - 1 : a));
  };

  const sendAll = async () => {
    abort.current = new AbortController();
    let sent = 0;
    for (let i = 0; i < picks.length; i++) {
      const p = picks[i]!;
      setSending({ i, p: 0 });
      try {
        await sendMedia(chatId, p.file, { caption: p.caption, replyTo: i === 0 ? replyTo?.id : null }, (f) => setSending({ i, p: f }), abort.current.signal);
        sent++;
      } catch (e) {
        toast.error(t("{name}: {why}", { name: p.file.name, why: errorMessage(e) }));
        if ((e as { code?: string }).code === "aborted") break;
      }
    }
    setSending(null);
    if (sent) toast.success(sent === 1 ? t("Sent.") : t("{n} files sent.", { n: sent }));
    close();
    onDone();
  };

  const total = sending ? (sending.i + sending.p) / picks.length : 0;
  return createPortal(
    <div role="dialog" aria-modal="true" aria-label={t("Send to {name}", { name: chatName })}
      className="fixed inset-0 z-[55] flex flex-col bg-[#e9edef] text-[#111b21] dark:bg-[#0b141a] dark:text-[#e9edef]"
      style={{ paddingTop: "env(safe-area-inset-top)", paddingBottom: "env(safe-area-inset-bottom)" }}>
      <header className="flex shrink-0 items-center gap-2 px-2 py-2">
        <button type="button" onClick={close} aria-label={t("Close")} className="grid size-11 place-items-center rounded-full hover:bg-black/5 dark:hover:bg-white/10"><XIcon size={22} /></button>
        <p className="min-w-0 flex-1 truncate text-[15px] font-medium">{t("Send to {name}", { name: chatName })}</p>
      </header>
      <div className="grid min-h-0 flex-1 place-items-center p-3">
        {cur.kind === "image" ? (
          <img src={cur.url} alt={cur.file.name} className="max-h-full max-w-full rounded-sm object-contain" />
        ) : cur.kind === "video" ? (
          <video src={cur.url} controls playsInline className="max-h-full max-w-full rounded-sm bg-black" />
        ) : (
          <div className="grid justify-items-center gap-2 rounded-[12px] bg-white p-8 text-center shadow-sm dark:bg-[#202c33]">
            <FileIcon size={56} weight="fill" className="text-[#8696a0]" />
            <p className="max-w-[16rem] text-[14px] font-medium break-all">{cur.file.name}</p>
            <p className="text-[12.5px] text-muted">{formatBytes(cur.file.size)}</p>
          </div>
        )}
      </div>
      <div className="grid shrink-0 gap-2 px-3 pb-3">
        <input value={cur.caption} maxLength={1000} disabled={!!sending}
          onChange={(e) => { const v = e.target.value; setPicks((p) => p.map((x, j) => (j === Math.min(at, p.length - 1) ? { ...x, caption: v } : x))); }}
          onKeyDown={(e) => { if (e.key === "Enter" && !e.nativeEvent.isComposing) { e.preventDefault(); if (!sending) void sendAll(); } }}
          placeholder={t("Add a caption")} aria-label={t("Caption")}
          className="h-11 w-full min-w-0 rounded-[22px] bg-white px-4 text-[15px] focus:outline-none dark:bg-[#2a3942]" />
        <div className="flex min-w-0 items-center gap-2">
          <ul className="flex min-w-0 flex-1 gap-2 overflow-x-auto py-1">
            {picks.map((p, i) => (
              <li key={`${p.file.name}-${i}`} className="relative shrink-0">
                <button type="button" onClick={() => setAt(i)} aria-label={p.file.name}
                  className={cn("grid size-13 place-items-center overflow-hidden rounded-[8px] bg-white ring-2 dark:bg-[#202c33]", i === at ? "ring-[#00a884]" : "ring-transparent")}>
                  {p.kind === "image" ? <img src={p.url} alt="" className="size-full object-cover" />
                    : p.kind === "video" ? <VideoCameraIcon size={22} className="text-[#8696a0]" />
                      : <FileIcon size={22} className="text-[#8696a0]" />}
                </button>
                {!sending ? (
                  <button type="button" onClick={() => remove(i)} aria-label={t("Remove {name}", { name: p.file.name })}
                    className="absolute -top-1.5 -right-1.5 grid size-5 place-items-center rounded-full bg-[#54656f] text-white"><XIcon size={11} weight="bold" /></button>
                ) : null}
              </li>
            ))}
            {!sending ? (
              <li className="shrink-0">
                <button type="button" onClick={onAddMore} aria-label={t("Add more")} className="grid size-13 place-items-center rounded-[8px] border border-dashed border-[#8696a0] text-[#8696a0]"><PlusIcon size={20} /></button>
              </li>
            ) : null}
          </ul>
          <button type="button" onClick={() => void sendAll()} disabled={!!sending} aria-label={t("Send")}
            className="relative grid size-13 shrink-0 place-items-center rounded-full bg-[#00a884] text-white shadow disabled:opacity-90">
            {sending ? (
              <>
                <svg viewBox="0 0 36 36" className="absolute inset-0 size-full -rotate-90" aria-hidden>
                  <circle cx="18" cy="18" r="16" fill="none" stroke="rgba(255,255,255,0.3)" strokeWidth="3" />
                  <circle cx="18" cy="18" r="16" fill="none" stroke="white" strokeWidth="3" strokeDasharray={`${Math.round(total * 100.5)} 100.5`} />
                </svg>
                <span className="text-[11px] font-semibold tabular">{Math.round(total * 100)}%</span>
              </>
            ) : <PaperPlaneRightIcon size={22} weight="fill" />}
            {!sending && picks.length > 1 ? <span className="absolute -top-1 -right-1 grid size-5 place-items-center rounded-full bg-white text-[11px] font-semibold text-[#00a884] tabular">{picks.length}</span> : null}
          </button>
        </div>
        {sending ? <p role="status" className="text-center text-[12px] text-muted">{t("Sending {i} of {n}…", { i: sending.i + 1, n: picks.length })}</p> : null}
      </div>
    </div>,
    document.body,
  );
}
