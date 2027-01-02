import { useSettings } from "../shared/lib/settings";

/** The four segments of a row's gauge, each with the states it covers. */
const STEPS = [
  { name: "form", states: ["created", "form_captured"] },
  { name: "texts", states: ["drafted"] },
  { name: "fill", states: ["answers_checked"] },
  { name: "send", states: ["filled", "reviewed", "form_checked", "validated"] },
] as const;

const COLORS = { done: "bg-plus", current: "bg-link", blocked: "bg-minus", next: "bg-outline" };

/** A row's gauge, named after its step: none done before it is started, its step red while blocked. */
export default function Steps({ state, started, blocked }: { state: string; started: boolean; blocked: boolean }) {
  const { t } = useSettings();
  const current = STEPS.findIndex((step) => (step.states as readonly string[]).includes(state));
  const step = STEPS[current];
  if (!step) return null; // dropped, or a state with no step
  return (
    <span role="img" aria-label={t("applications.gauge", { n: current + 1, step: t(`applications.step.${step.name}`) })} className="flex gap-1">
      {STEPS.map(({ name }, index) => {
        const status = !started || index > current ? "next" : index < current ? "done" : blocked ? "blocked" : "current";
        return <span key={name} data-step={status} className={`h-1 flex-1 rounded-full ${COLORS[status]}`} />;
      })}
    </span>
  );
}
