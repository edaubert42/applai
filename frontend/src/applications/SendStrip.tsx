import type { Applications, Row } from "../api";
import { matches, type ContractChoice } from "../shared/ContractFilter";
import { useDemo } from "../shared/lib/demo";
import { useSettings, useStored } from "../shared/lib/settings";
import SendColumns, { outcome, type Counted } from "./SendColumns";

type Period = "week" | "month" | "all";
const PERIODS: readonly Period[] = ["week", "month", "all"];
const DAYS = { week: 7, month: 30 };

/**
 * How the search goes: the sends of a period, the share of each answer and the columns, from the board
 * loaded. A send counts once, at the furthest point it reached: an interview, else a refusal, else
 * an exchange with the company, else none.
 */
export default function SendStrip({ groups, contract }: { groups: Applications; contract: ContractChoice }) {
  const { t, language } = useSettings();
  const demo = useDemo();
  // "" is no choice yet: the demo's answer may come after the first render.
  const [choice, setChoice] = useStored<Period | "">("applai.period", ["", ...PERIODS], "");
  const period = choice || (demo ? "all" : "week"); // the demo's past sends are months old
  const sends = [...groups.interviews, ...groups.exchanges, ...groups.sent, ...groups.refused, ...groups.archived].filter(
    (row): row is Row & { sent_at: string } => row.sent_at !== null,
  );
  if (sends.length === 0) return null;

  // Whole local days, today included. sent_at is a fixed-format UTC string: it sorts as text.
  const today = new Date();
  const from =
    period === "all"
      ? new Date(sends.map((row) => row.sent_at).sort()[0]!)
      : new Date(today.getFullYear(), today.getMonth(), today.getDate() - DAYS[period] + 1);
  const matching = sends.filter((row) => matches(contract, row));
  const counted = matching.filter((row) => new Date(row.sent_at) >= from);
  const interviews = counted.filter((row) => outcome(row) === "interview").length;
  const refusals = counted.filter((row) => outcome(row) === "refusal").length;
  const responses = counted.filter((row) => outcome(row) !== "unanswered").length;
  // A refusal's date is its mail's, else the move's. Its send is in no figure when older than the period.
  const older = matching.filter(
    (row) =>
      new Date(row.sent_at) < from &&
      outcome(row) === "refusal" &&
      new Date(row.refusal_received_at ?? row.changed_at) >= from,
  ).length;

  const rate = (n: number, decimals = 0) =>
    counted.length === 0
      ? "–"
      : new Intl.NumberFormat(language, { style: "percent", maximumFractionDigits: decimals }).format(n / counted.length);
  const count = (key: Counted, n: number) =>
    t(`applications.strip.${key}.${new Intl.PluralRules(language).select(n) === "one" ? "one" : "other"}`, { n });
  const figures = [
    ["sent", counted.length, t("applications.strip.since", { day: from.toLocaleDateString(language, { day: "numeric", month: "short" }) })],
    ["return_rate", rate(responses), count("responses", responses)],
    ["refusal_rate", rate(refusals), count("refusals", refusals)],
    ["interview_rate", rate(interviews, 1), count("interviews", interviews)],
  ] as const;

  return (
    <section aria-label={t("applications.strip.label")} className="space-y-5 rounded-block border border-border bg-surface p-5">
      <div role="group" aria-label={t("applications.strip.period")} className="flex w-fit flex-wrap gap-1 rounded-pill bg-raised p-1">
        {PERIODS.map((name) => (
          <button
            key={name}
            type="button"
            aria-pressed={name === period}
            onClick={() => setChoice(name)}
            className={`min-h-11 cursor-pointer rounded-pill px-4 text-sm font-medium focus-visible:outline-2 focus-visible:outline-link ${
              name === period ? "blue-pill" : "text-muted hover:text-text"
            }`}
          >
            {t(`applications.strip.${name}`)}
          </button>
        ))}
      </div>
      <dl className="grid grid-cols-2 gap-4 divide-border sm:grid-cols-4 sm:gap-0 sm:divide-x">
        {figures.map(([key, value, line]) => (
          <div key={key} className="sm:px-4 sm:first:pl-0">
            <dt className="text-sm text-muted">{t(`applications.strip.${key}`)}</dt>
            <dd className="text-3xl font-semibold">{value}</dd>
            <dd className="text-sm text-muted">{line}</dd>
          </div>
        ))}
      </dl>
      <SendColumns sends={counted} period={period} from={from} older={older} count={count} />
    </section>
  );
}
