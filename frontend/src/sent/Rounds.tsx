import { useRef, useState } from "react";
import { flushSync } from "react-dom";
import { api, type Round, type Row } from "../api";
import ConfirmPanel from "../applications/ConfirmPanel";
import RoundButton, { orGone } from "../shared/RoundButton";
import { useRoundTime } from "../shared/lib/rounds";
import { useSettings } from "../shared/lib/settings";
import { button } from "../shared/lib/styles";
import RoundForm from "./RoundForm";

const PILLS = {
  "rounds.status.done": "border-plus-border bg-plus-bg text-plus",
  "rounds.status.planned": "border-raised bg-raised text-link",
  "rounds.status.cancelled": "border-raised bg-raised text-muted",
  "rounds.process.to_record": "border-unknown-border bg-unknown-bg text-unknown",
  "rounds.process.to_schedule": "border-unknown-border bg-unknown-bg text-unknown",
};

/** The interview rounds of an application, in order, to add, change, close or delete one; read only
 * once refused. onChanged: the board loads again, and row with it. */
export default function Rounds({ row, onChanged }: { row: Row; onChanged: () => void }) {
  const { t } = useSettings();
  const time = useRoundTime();
  const id = row.id as number;
  const open = row.state === "sent";
  const [editing, setEditing] = useState<Round | "new" | null>(null);
  const [deleting, setDeleting] = useState<number | null>(null);
  const opener = useRef<HTMLElement | null>(null); // the button to give the focus back to
  const edit = (what: Round | "new", from: HTMLElement) => {
    opener.current = from;
    setEditing(what);
  };
  const close = () => {
    flushSync(() => setEditing(null)); // the button is enabled again before it takes the focus
    opener.current?.focus();
  };
  const status = (round: Round) => {
    if (round.status !== "planned" || !open) return `rounds.status.${round.status}` as const;
    if (row.process === "to_record" && round.position === row.round_position) return "rounds.process.to_record";
    return time(round) ? "rounds.status.planned" : "rounds.process.to_schedule";
  };

  return (
    <div className="space-y-5">
      {row.rounds.length === 0 && <p className="text-muted">{t("rounds.none")}</p>}
      <ol className="space-y-5">
        {row.rounds.map((round) => (
          <li key={round.id} className="space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="flex items-center gap-3 font-semibold">
                {round.position !== null && (
                  <span className="flex size-7 shrink-0 items-center justify-center rounded-pill border border-outline text-sm">{round.position}</span>
                )}
                {t(`rounds.kind.${round.kind}`)}
              </h3>
              <span className={`rounded-pill border px-3 py-1 text-sm ${PILLS[status(round)]}`}>{t(status(round))}</span>
            </div>
            {time(round) && <p className="text-sm">{time(round)}</p>}
            {round.person && <p className="text-sm text-muted [overflow-wrap:anywhere]">{round.person}</p>}
            {round.link && (
              <a href={round.link} target="_blank" rel="noopener noreferrer" className="inline-flex min-h-11 items-center text-sm font-semibold text-link">
                {t("rounds.link")}
              </a>
            )}
            {open && (
              <div className="flex flex-wrap gap-2">
                <RoundButton id={id} round={round} status={round.status === "planned" ? "done" : "planned"} onDone={onChanged} />
                {round.status === "planned" && <RoundButton id={id} round={round} status="cancelled" onDone={onChanged} />}
                <button type="button" disabled={editing !== null} onClick={(event) => edit(round, event.currentTarget)} className={button}>
                  {t("rounds.change")}
                </button>
                {deleting !== round.id && (
                  <button type="button" onClick={() => setDeleting(round.id)} className={button}>{t("rounds.delete")}</button>
                )}
              </div>
            )}
            {open && deleting === round.id && (
              <ConfirmPanel
                kind="delete_round" call={() => orGone(api.deleteRound(id, round.id))}
                onDone={() => { setDeleting(null); onChanged(); }} onCancel={() => setDeleting(null)}
              />
            )}
          </li>
        ))}
      </ol>
      {open && (
        <button type="button" disabled={editing !== null} onClick={(event) => edit("new", event.currentTarget)} className={button}>
          {t("rounds.add")}
        </button>
      )}
      {editing && <RoundForm id={id} round={editing === "new" ? null : editing} refused={!open} onClose={close} onChanged={onChanged} />}
    </div>
  );
}
