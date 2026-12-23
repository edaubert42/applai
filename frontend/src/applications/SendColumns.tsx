import type { Row } from "../api";
import { useSettings } from "../shared/lib/settings";

type Unit = "day" | "week" | "month";
export type Outcome = "interview" | "refusal" | "exchange" | "unanswered";
/** What the strip counts in words, one or several. */
export type Counted = "sends" | "responses" | "refusals" | "interviews" | "exchanges" | "older";

/** From the bottom of a column up, each with its colour. */
const PARTS = [
  ["interview", "bg-score"],
  ["refusal", "bg-minus-border"],
  ["exchange", "bg-status-orange"],
  ["unanswered", "bg-outline"],
] as const;
const BAR = 116; // px, the tallest column

/** The furthest point a send reached: an interview (even refused since), else a refusal, else an exchange, else none. */
export const outcome = (row: Row): Outcome =>
  row.interview_at !== null ? "interview" : row.state === "refused" ? "refusal" : row.exchange_at !== null ? "exchange" : "unanswered";

/** The local day, Monday or first of the month of a date. Calendar sums, so summer time moves nothing. */
function startOf(date: Date, unit: Unit): Date {
  const back = unit === "week" ? (date.getDay() + 6) % 7 : 0;
  return new Date(date.getFullYear(), date.getMonth(), unit === "month" ? 1 : date.getDate() - back);
}

/** The start of every day, week or month from a date to today. */
function starts(from: Date, unit: Unit): Date[] {
  const all: Date[] = [];
  const today = new Date();
  for (let at = startOf(from, unit); at <= today; ) {
    all.push(at);
    const [month, days] = unit === "month" ? [1, 0] : [0, unit === "week" ? 7 : 1];
    at = startOf(new Date(at.getFullYear(), at.getMonth() + month, at.getDate() + days), unit);
  }
  return all;
}

interface Props {
  /** The sends the figures count. */
  sends: (Row & { sent_at: string })[];
  period: "week" | "month" | "all";
  from: Date;
  /** The refusals received in the period for sends older than it. */
  older: number;
  count: (key: Counted, n: number) => string;
}

/** The sends of each day, week or month of the period, and what they became. */
export default function SendColumns({ sends, period, from, older, count }: Props) {
  const { t, language } = useSettings();
  let unit: Unit = period === "week" ? "day" : "week";
  if (period === "all" && starts(from, "week").length > 12) unit = "month";

  const tally = (rows: Row[]) => {
    const n = { interview: 0, refusal: 0, exchange: 0, unanswered: 0 };
    for (const row of rows) n[outcome(row)] += 1;
    return n;
  };
  const columns = starts(from, unit).map((at) => {
    const rows = sends.filter((row) => startOf(new Date(row.sent_at), unit).getTime() === at.getTime());
    return { at, total: rows.length, parts: tally(rows) };
  });
  const tallest = Math.max(1, ...columns.map((column) => column.total));
  const legend = tally(sends);
  const label = (at: Date) =>
    unit === "day"
      ? `${at.toLocaleDateString(language, { weekday: "short" })} ${at.getDate()}`
      : at.toLocaleDateString(language, unit === "week" ? { day: "numeric", month: "short" } : { month: "short" });

  return (
    <div className="space-y-3 border-t border-border pt-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="font-semibold">{t(`applications.strip.per_${unit}`)}</h3>
        <div className="flex flex-wrap gap-x-6 gap-y-1 text-sm">
          {PARTS.map(([part, colour]) => (
            <span key={part} className="flex items-center gap-2">
              <span aria-hidden="true" className={`size-2.5 rounded-sm ${colour}`} />
              {t(`applications.strip.legend.${part}`, { n: legend[part] })}
            </span>
          ))}
        </div>
      </div>
      <div className="flex overflow-x-auto">
        {columns.map(({ at, total, parts }) => (
          <div
            key={at.getTime()}
            role="img"
            aria-label={t("applications.strip.column", {
              when: label(at),
              sends: count("sends", total),
              interviews: count("interviews", parts.interview),
              refusals: count("refusals", parts.refusal),
              exchanges: count("exchanges", parts.exchange),
              unanswered: t("applications.strip.unanswered", { n: parts.unanswered }),
            })}
            className="flex min-w-6 flex-1 flex-col items-center"
          >
            <span className="flex h-36 flex-col items-center justify-end">
              <span className="mb-1 text-sm font-semibold">{total}</span>
              {/* Reversed: the first part is at the bottom, the last one drawn at the top is rounded. */}
              <span className="flex w-6 flex-col-reverse gap-0.5 [&>:last-child]:rounded-t">
                {PARTS.filter(([part]) => parts[part] > 0).map(([part, colour]) => (
                  <span key={part} className={`min-h-0.5 ${colour}`} style={{ height: (parts[part] / tallest) * BAR }} />
                ))}
              </span>
            </span>
            <span className="w-full border-t border-border pt-2 text-center text-xs text-muted">{label(at)}</span>
          </div>
        ))}
      </div>
      {older > 0 && <p className="text-sm text-muted">{count("older", older)}</p>}
    </div>
  );
}
