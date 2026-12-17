import { useCallback, useEffect, useRef, useState } from "react";
import { api, type Services } from "../api";
import ReloadExtension from "../shared/ReloadExtension";
import { serverMessages } from "../shared/lib/server-message";
import { STATE_DOT, serviceHint, serviceName, worstState } from "../shared/lib/service-state";
import { useSettings } from "../shared/lib/settings";

const SERVICES_MS = 60_000;

/**
 * The worst state of /api/services, in the header: a dot, and when not green a button that counts and
 * names the services at fault and opens their errors, with a link to Réglages; a click outside closes them. It asks again each time scanEnds changes, each return of
 * the window's focus and each minute.
 */
export default function ServicesChip({ scanEnds, onOpenSettings }: { scanEnds: number; onOpenSettings: () => void }) {
  const { t, lookup, formatTime } = useSettings();
  const [services, setServices] = useState<Services | null>(null);
  const [open, setOpen] = useState(false);
  const [asks, setAsks] = useState(0);
  const ask = useCallback(() => setAsks((count) => count + 1), []);
  const box = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let current = true;
    api.services().then(
      (next) => current && setServices(next),
      () => current && setServices(null), // no state known: no dot
    );
    return () => {
      current = false;
    };
  }, [asks, scanEnds]);
  useEffect(() => {
    window.addEventListener("focus", ask);
    const timer = setInterval(() => {
      if (document.visibilityState === "visible") ask();
    }, SERVICES_MS);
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

  if (!services) return null;
  const { state, at_fault } = worstState(services);
  const dot = `size-3 shrink-0 rounded-pill ${STATE_DOT[state]}`;

  if (state === "green") return <span role="img" aria-label={t("services.green")} className={dot} />;
  const n = at_fault.length;
  const names = at_fault.map((service) => serviceName(service.id, lookup)).join(", ");
  const label = t(`services.${state}`, { names });
  const text = state === "red" ? t("services.chip.red", { n }) : t(`services.chip.orange.${n === 1 ? "one" : "other"}`, { n });
  return (
    <div ref={box} className="relative">
      <button
        type="button"
        aria-label={label}
        aria-expanded={open}
        title={label}
        onClick={() => setOpen(!open)}
        className="inline-flex min-h-11 cursor-pointer items-center gap-2 text-sm font-medium underline focus-visible:outline-2 focus-visible:outline-link"
      >
        <span aria-hidden="true" className={dot} />
        {text}
      </button>
      {open && (
        <div className="absolute right-0 z-10 mt-1 w-96 max-w-[90vw] rounded-block border border-border bg-surface p-4 shadow-lg">
          <ul aria-label={t("services.errors")} className="flex flex-col gap-3 text-sm [overflow-wrap:anywhere]">
            {at_fault.map((service) => (
              <li key={service.id}>
                <p className="font-semibold">
                  {serviceName(service.id, lookup)}
                  {service.last_error_at && <span className="ml-2 font-normal text-muted">{formatTime(service.last_error_at)}</span>}
                </p>
                <p>{service.last_error ? serverMessages(service.last_error, lookup) : serviceHint(service, lookup)}</p>
                <ReloadExtension service={service} onServices={setServices} />
              </li>
            ))}
          </ul>
          <a
            href="#settings"
            onClick={(event) => {
              event.preventDefault();
              setOpen(false);
              onOpenSettings();
            }}
            className="mt-3 inline-block text-sm font-medium underline focus-visible:outline-2 focus-visible:outline-link"
          >
            {t("nav.settings")}
          </a>
        </div>
      )}
    </div>
  );
}
