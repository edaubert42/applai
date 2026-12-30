import type { Row } from "../api";
import { currentRound, stage, useRoundTime } from "../shared/lib/rounds";
import { useSettings } from "../shared/lib/settings";

const COLORS = { done: "bg-status-green", current: "bg-score", to_come: "bg-border" };

/** Where the hiring process of a row with rounds stands: a segment per round, then a line that says the
 * same in words. A refused one has no process: only its current round and how many are done. */
export default function RoundProgress({ row }: { row: Row }) {
  const { t, formatDate } = useSettings();
  const time = useRoundTime();
  const { process } = row;
  const current = currentRound(row);
  const kept = row.rounds.filter((round) => round.position !== null);
  const done = kept.filter((round) => round.status === "done").length;
  const lead = process === "upcoming" ? current && time(current) : process && t(`rounds.process.${process}`);
  const words = [
    process === "to_record" && t("rounds.hint.to_record", { done: t("rounds.status.done") }),
    process === "waiting" && (row.answer_late ? t("rounds.hint.answer_late", { day: formatDate(row.answer_late) }) : t("rounds.hint.waiting")),
    current && t(`rounds.kind.${current.kind}`),
    process === "to_record" && current && time(current),
    done > 0 && t(`rounds.done.${done === 1 ? "one" : "other"}`, { n: done }),
  ].filter(Boolean);
  return (
    <div className="basis-full space-y-2">
      <div aria-hidden="true" className="flex gap-1.5">
        {kept.map((round) => {
          const segment = stage(round, current);
          return <span key={round.id} data-segment={segment} className={`h-1.5 flex-1 rounded-pill ${COLORS[segment]}`} />;
        })}
      </div>
      <p className="text-sm text-muted">
        {lead && <strong className="text-text">{lead}</strong>}
        {(lead ? ["", ...words] : words).join(" · ")}
      </p>
    </div>
  );
}
