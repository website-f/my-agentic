/** A photo or video full screen, like WhatsApp: black, the sender and time on top, download,
 * and Back / Escape / tap outside to close. */
import { ArrowLeftIcon, DownloadSimpleIcon } from "@phosphor-icons/react";
import { useEffect } from "react";
import { createPortal } from "react-dom";

import { useT } from "@/i18n";
import { useBackClose } from "@/lib/back-close";
import { mediaUrl, type WaMessage } from "@/lib/wa";

export function MediaViewer({ chatId, m, title, when, onClose }: { chatId: string; m: WaMessage; title: string; when: string; onClose: () => void }) {
  const t = useT();
  useBackClose(true, onClose);
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [onClose]);
  const kind = m.media?.kind;
  const src = mediaUrl(chatId, m.id);
  return createPortal(
    <div role="dialog" aria-modal="true" aria-label={title} className="fixed inset-0 z-[60] flex flex-col bg-black/95 text-white"
      style={{ paddingTop: "env(safe-area-inset-top)", paddingBottom: "env(safe-area-inset-bottom)" }}>
      <header className="flex shrink-0 items-center gap-2 px-2 py-2">
        <button type="button" onClick={onClose} aria-label={t("Close")} className="grid size-11 place-items-center rounded-full hover:bg-white/10"><ArrowLeftIcon size={22} /></button>
        <div className="grid min-w-0 flex-1">
          <p className="truncate text-[15px] font-medium">{title}</p>
          <p className="truncate text-[12px] text-white/70">{when}</p>
        </div>
        <a href={mediaUrl(chatId, m.id, true)} aria-label={t("Download")} title={t("Download")} className="grid size-11 place-items-center rounded-full hover:bg-white/10"><DownloadSimpleIcon size={22} /></a>
      </header>
      <div className="grid min-h-0 flex-1 place-items-center p-2" onClick={(e) => { if (e.target === e.currentTarget) onClose(); }}>
        {kind === "video" ? (
          <video src={src} controls autoPlay playsInline poster={m.media?.thumb ?? undefined} className="max-h-full max-w-full rounded-sm bg-black" />
        ) : (
          <img src={src} alt={m.text || t("Photo")} className="max-h-full max-w-full object-contain" />
        )}
      </div>
      {m.text ? <p className="max-h-32 shrink-0 overflow-y-auto px-4 pb-3 text-center text-[14px] whitespace-pre-wrap">{m.text}</p> : null}
    </div>,
    document.body,
  );
}
