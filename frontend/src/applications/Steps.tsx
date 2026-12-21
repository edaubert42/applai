import { useSettings } from "../shared/lib/settings";

/** The five steps of a card's line, each with the states it covers. */
const STEPS = [
  { name: "form", states: ["created", "form_captured"] },
  { name: "texts", states: ["drafted"] },
  { name: "fill", states: ["answers_checked", "filled"] },
  { name: "check", states: ["reviewed", "form_checked"] },
  { name: "send", states: ["validated"] },
] as const;

/** A progress line across the card: dots joined by a line, each step named under its dot. */
export default function Steps({ state }: { state: string }) {
  const { t } = useSettings();
  const current = STEPS.findIndex((step) => (step.states as readonly string[]).includes(state));
  if (current < 0) return null; // dropped, or a state with no step
  const dot = { done: "size-3.5 bg-plus", current: "size-4 border-[3px] border-link bg-surface", next: "size-3.5 border-2 border-outline bg-surface" };
  return (
    <div className="flex basis-full py-1 text-sm">
      {STEPS.map((step, index) => {
        const status = index < current ? "done" : index === current ? "current" : "next";
        return (
          <span
            key={step.name}
            data-step={status}
            aria-current={status === "current" ? "step" : undefined}
            className={`relative flex flex-1 flex-col items-center gap-1.5 text-center ${status === "current" ? "font-semibold text-link" : "text-muted"}`}
          >
            {index > 0 && (
              <span
                aria-hidden="true"
                data-line={index <= current ? "done" : "next"}
                className={`absolute top-[7px] right-1/2 h-0.5 w-full ${index <= current ? "bg-plus" : "bg-outline"}`}
              />
            )}
            <span aria-hidden="true" className="relative z-10 flex h-4 items-center">
              <span className={`block rounded-full ${dot[status]}`} />
            </span>
            {t(`applications.step.${step.name}`)}
          </span>
        );
      })}
    </div>
  );
}
