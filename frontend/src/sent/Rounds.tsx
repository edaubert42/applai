import { useRef, useState } from "react";
import { flushSync } from "react-dom";
import { api, type Round, type Row } from "../api";
import ConfirmPanel from "../applications/ConfirmPanel";
import { currentRound, stage, useRoundTime } from "../shared/lib/rounds";
import { useSettings } from "../shared/lib/settings";
import { button } from "../shared/lib/styles";
import Debrief, { type Draft } from "./Debrief";
import PrepSheet from "./PrepSheet";
import RoundButton, { orGone } from "./RoundButton";
import RoundForm from "./RoundForm";
import Training from "./Training";

const PILLS = {
  "rounds.status.done": "border-plus-border bg-plus-bg text-plus",
  "rounds.status.planned": "border-raised bg-raised text-link",
  "rounds.status.cancelled": "border-raised bg-raised text-muted",
  "rounds.process.to_record": "border-unknown-border bg-unknown-bg text-unknown",
  "rounds.process.to_schedule": "border-unknown-border bg-unknown-bg text-unknown",
};

const CIRCLES = {
  done: "border-status-green bg-status-green text-surface",
  current: "border-score bg-score text-surface",
  to_come: "border-outline",
  cancelled: "border-border text-muted",
};

/** The interview rounds of an application, in order, to add, change, close or delete one; once refused
 * or archived, only their debriefs can change. debrief: the round whose debrief takes the place of the list, by its id.
 * onChanged: the board loads again, and row with it. */
export default function Rounds({ row, debrief, onDebrief, onChanged }: {
  row: Row; debrief: number | null; onDebrief: (round: number | null) => void; onChanged: () => void;
}) {
  const { t } = useSettings();
  const time = useRoundTime();
  const id = row.id as number;
  const open = row.state === "sent" && row.archived_at === null;
  const [editing, setEditing] = useState<Round | "new" | null>(null);
  const [deleting, setDeleting] = useState<number | null>(null);
  const [training, setTraining] = useState<number | null>(null); // the round trained on, in place of the list
  const [typed, setTyped] = useState<Record<number, string>>({}); // by question: kept when the training closes
  const [drafts, setDrafts] = useState<Record<number, Draft | undefined>>({}); // by round: kept when a debrief closes
  const debriefed = debrief === null ? undefined : (row.rounds.find((round) => round.id === debrief) ?? drafts[debrief]?.round);
  const trained = debriefed ? undefined : row.rounds.find((round) => round.id === training);
  const opener = useRef<HTMLElement | null>(null); // the button to give the focus back to
  const edit = (what: Round | "new", from: HTMLElement) => {
    opener.current = from;
    setEditing(what);
  };
  const close = () => {
    flushSync(() => { // the button is enabled, or shown, again before it takes the focus
      setEditing(null);
      setTraining(null);
    });
    opener.current?.focus();
  };
  const closeDebrief = (round: Round) => {
    flushSync(() => onDebrief(null)); // the list is shown again before one of its buttons takes the focus
    document.getElementById(`debrief-${round.id}`)?.focus();
  };
  const status = (round: Round) => {
    if (round.status !== "planned" || !open) return `rounds.status.${round.status}` as const;
    if (row.process === "to_record" && round.position === row.round_position) return "rounds.process.to_record";
    return time(round) ? "rounds.status.planned" : "rounds.process.to_schedule";
  };

  return (
    <>
    {trained && <Training key={trained.id} id={id} round={trained} typed={typed} setTyped={setTyped} onBack={close} onChanged={onChanged} />}
    {debriefed && (
      <Debrief
        key={debriefed.id} row={row} round={debriefed} typed={drafts[debriefed.id]}
        setTyped={(draft) => setDrafts((old) => ({ ...old, [debriefed.id]: draft }))}
        onClose={() => closeDebrief(debriefed)} onChanged={onChanged}
      />
    )}
    <div hidden={(trained ?? debriefed) !== undefined} className="space-y-5">
      {row.rounds.length === 0 && <p className="text-muted">{t("rounds.none")}</p>}
      <ol className="space-y-5">
        {row.rounds.map((round, at) => {
          // Refused or archived, no round is the current one: the process is over.
          const drawn = round.position === null ? "cancelled" : stage(round, open ? currentRound(row) : undefined);
          return (
          <li key={round.id} className="relative space-y-2 pl-10">
            <span data-stage={drawn} className={`absolute top-0 left-0 flex size-7 items-center justify-center rounded-pill border text-sm font-semibold ${CIRCLES[drawn]}`}>
              {drawn === "done" ? "✓" : (round.position ?? "–")}
            </span>
            {at < row.rounds.length - 1 && <span data-line aria-hidden="true" className="absolute top-7 -bottom-5 left-3.5 w-px bg-outline" />}
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="font-semibold">{t(`rounds.kind.${round.kind}`)}</h3>
              <span className={`rounded-pill border px-3 py-1 text-sm ${PILLS[status(round)]}`}>{t(status(round))}</span>
            </div>
            {time(round) && <p className="text-sm">{time(round)}</p>}
            {round.person && <p className="text-sm text-muted [overflow-wrap:anywhere]">{round.person}</p>}
            {round.link && (
              <a href={round.link} target="_blank" rel="noopener noreferrer" className="inline-flex min-h-11 items-center text-sm font-semibold text-link">
                {t("rounds.link")}
              </a>
            )}
            {(round.status === "done" || round.debrief) && (
              <button id={`debrief-${round.id}`} type="button" disabled={editing !== null} onClick={() => onDebrief(round.id)} className={button}>
                {t("debrief.title")}
              </button>
            )}
            {open && (
              <div className="flex flex-wrap gap-2">
                <RoundButton
                  id={id} round={round} status={round.status === "planned" ? "done" : "planned"} onDone={onChanged}
                  onMarked={round.status === "planned" ? () => onDebrief(round.id) : undefined}
                />
                {round.status === "planned" && <RoundButton id={id} round={round} status="cancelled" onDone={onChanged} />}
                <button type="button" disabled={editing !== null} onClick={(event) => edit(round, event.currentTarget)} className={button}>
                  {t("rounds.change")}
                </button>
                {round.status !== "cancelled" && (
                  <button type="button" disabled={editing !== null} onClick={(event) => { opener.current = event.currentTarget; setTraining(round.id); }} className={button}>
                    {t("training.title")}
                  </button>
                )}
                {deleting !== round.id && (
                  <button type="button" onClick={() => setDeleting(round.id)} className={button}>{t("rounds.delete")}</button>
                )}
              </div>
            )}
            <PrepSheet id={id} round={round} open={open && round.status === "planned"} shown={round.id === currentRound(row)?.id} onChanged={onChanged} />
            {open && deleting === round.id && (
              <ConfirmPanel
                kind="delete_round" call={() => orGone(api.deleteRound(id, round.id))}
                onDone={() => { setDeleting(null); onChanged(); }} onCancel={() => setDeleting(null)}
              />
            )}
          </li>
          );
        })}
      </ol>
      {open && (
        <button type="button" disabled={editing !== null} onClick={(event) => edit("new", event.currentTarget)} className={button}>
          {t("rounds.add")}
        </button>
      )}
      {editing && <RoundForm id={id} round={editing === "new" ? null : editing} closed={open ? null : row.state === "sent" ? "archived" : "refused"} onClose={close} onChanged={onChanged} />}
    </div>
    </>
  );
}
