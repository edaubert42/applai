import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import { useSettings } from "./lib/settings";
import { button } from "./lib/styles";

/** An application's PDF as a URL the browser's viewer shows, or failed. */
export function usePdf(id: number, slot: string) {
  const [src, setSrc] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let current = true;
    let url: string | null = null;
    api.file(id, slot).then(
      (blob) => {
        if (!current) return;
        url = URL.createObjectURL(blob);
        setSrc(url);
      },
      () => current && setFailed(true),
    );
    return () => {
      current = false;
      if (url) URL.revokeObjectURL(url);
    };
  }, [id, slot]);
  return { src, failed };
}

/** A modal over the screen showing an application's PDF with the browser's viewer, or why it cannot. */
export default function PdfDialog({
  id, slot, name, onClose,
}: { id: number; slot: string; name: string; onClose: () => void }) {
  const { t } = useSettings();
  const { src, failed } = usePdf(id, slot);
  const close = useRef<HTMLButtonElement>(null);

  useEffect(() => close.current?.focus(), []);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => event.key === "Escape" && onClose();
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose]);

  return (
    <div
      data-testid="pdf-backdrop"
      onClick={(event) => event.target === event.currentTarget && onClose()}
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4"
    >
      <div
        role="dialog" aria-modal="true" aria-label={name}
        className="flex h-full max-h-[90vh] w-full max-w-215 flex-col gap-3 rounded-block bg-surface p-4"
      >
        <div className="flex items-center justify-between gap-3">
          <h3 className="text-lg font-semibold [overflow-wrap:anywhere]">{name}</h3>
          <button ref={close} type="button" onClick={onClose} className={button}>{t("validation.preview.close")}</button>
        </div>
        {failed && <p role="alert" className="text-minus">{t("validation.preview.error")}</p>}
        {src && <iframe src={src} title={name} className="w-full flex-1 rounded-block border border-border bg-white" />}
      </div>
    </div>
  );
}
