import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, api, type UnseenRefusal } from "../api";
import RefusalButton from "../shared/RefusalButton";
import { Logo } from "../shared/ReviewCard";
import { useSettings } from "../shared/lib/settings";
import { button } from "../shared/lib/styles";

const REFUSALS_MS = 60_000;

/** « Vu » takes a refusal off the list; the application keeps its state. A 409 means it was no longer
 * the one stored (seen elsewhere, or a newer mail): onDone asks the list again. */
function SeenButton({ refusal, onDone }: { refusal: UnseenRefusal; onDone: () => void }) {
  const { t } = useSettings();
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);

  function click() {
    if (busy || refusal.refusal_received_at === null) return;
    setBusy(true);
    setFailed(false);
    api.refusalSeen(refusal.id, refusal.refusal_received_at).then(
      () => {
        setBusy(false);
        onDone();
      },
      (error: unknown) => {
        setBusy(false);
        if (error instanceof ApiError && error.status === 409) onDone();
        else setFailed(true);
      },
    );
  }

  return (
    <>
      <button type="button" disabled={busy} onClick={click} className={button}>
        {t("refusals.seen")}
      </button>
      {failed && <p role="alert" className="basis-full text-sm text-minus">{t("refusals.seen_failed")}</p>}
    </>
  );
}

/**
 * The refusals the watch read in a mail and the candidate has not marked seen, in the header: « 2 refus reçus »
 * opens the list (logo, company, title, the mail's date, its quote, « Vu », and « Confirmer » on a probable one);
 * a click outside closes it. Nothing with none. It asks again each time scanEnds changes, each return of the
 * window's focus and each minute.
 */
export default function RefusalsChip({ scanEnds }: { scanEnds: number }) {
  const { t, language } = useSettings();
  const [refusals, setRefusals] = useState<UnseenRefusal[]>([]);
  const [open, setOpen] = useState(false);
  const [asks, setAsks] = useState(0);
  const ask = useCallback(() => setAsks((count) => count + 1), []);
  const box = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let current = true;
    api.unseenRefusals().then(
      (next) => current && setRefusals(next),
      () => {}, // the list shown stays: a failed ask is not "no refusal"
    );
    return () => {
      current = false;
    };
  }, [asks, scanEnds]);
  useEffect(() => {
    window.addEventListener("focus", ask);
    const timer = setInterval(() => {
      if (document.visibilityState === "visible") ask();
    }, REFUSALS_MS);
    return () => {
      window.removeEventListener("focus", ask);
      clearInterval(timer);
    };
  }, [ask]);
  useEffect(() => {
    if (!open) return;
    const close = (event: PointerEvent) => box.current?.contains(event.target as Node) || setOpen(false);
    document.addEventListener("pointerdown", close);
    return () => document.removeEventListener("pointerdown", close);
  }, [open]);

  const n = refusals.length;
  if (n === 0) return null;
  return (
    <div ref={box} className="relative">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
        className="inline-flex min-h-11 cursor-pointer items-center text-sm font-medium underline focus-visible:outline-2 focus-visible:outline-link"
      >
        {t(n === 1 ? "refusals.chip.one" : "refusals.chip.other", { n })}
      </button>
      {open && (
        <div className="absolute right-0 z-10 mt-1 w-96 max-w-[90vw] rounded-block border border-border bg-surface p-4 shadow-lg">
          <ul aria-label={t("refusals.list")} className="flex flex-col gap-4 text-sm [overflow-wrap:anywhere]">
            {refusals.map((refusal) => (
              <li key={refusal.id} className="flex flex-wrap items-center gap-3">
                <div className="flex basis-full items-center gap-3">
                  <Logo card={refusal} className="size-10 shrink-0 rounded-xl" />
                  <div className="min-w-0">
                    <p className="font-semibold">
                      {t("refusals.heading", { company: refusal.company, title: refusal.title })}
                    </p>
                    {refusal.refusal_received_at && (
                      <p className="text-muted">
                        {t("refusals.date", {
                          day: new Date(refusal.refusal_received_at).toLocaleDateString(language, { day: "numeric", month: "short" }),
                        })}
                      </p>
                    )}
                  </div>
                </div>
                <p className={refusal.state === "sent" ? "basis-full text-unknown" : "basis-full"}>
                  {refusal.state === "sent" ? t("applications.refusal.probable", { quote: refusal.quote }) : `“${refusal.quote}”`}
                </p>
                {refusal.state === "sent" && (
                  <RefusalButton id={refusal.id} refused={false} onDone={ask} label="applications.refusal.confirm" />
                )}
                <SeenButton refusal={refusal} onDone={ask} />
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
