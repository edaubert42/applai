import { useRef, useState } from "react";
import { api, type Group, type Row } from "../api";
import ArchiveButton from "./ArchiveButton";
import ArchivePanel from "./ArchivePanel";
import ConfirmPanel from "./ConfirmPanel";
import ExchangeButton from "../shared/ExchangeButton";
import InterviewButton from "../shared/InterviewButton";
import MoreMenu from "./MoreMenu";
import { FailureSlot } from "../shared/OneClickButton";
import { Logo } from "../shared/ReviewCard";
import RefusalButton from "../shared/RefusalButton";
import RefusalNote from "./RefusalNote";
import ReplyMark from "../header/ReplyMark";
import RoundButton from "../sent/RoundButton";
import { DuplicateLine, RowLinks } from "./RowParts";
import { currentRound, useRoundTime } from "../shared/lib/rounds";
import { useSettings } from "../shared/lib/settings";
import { button } from "../shared/lib/styles";

/** The mark of an old workflow row, whose state is its Notion status as written: its group's. */
const OLD_MARKS: Partial<Record<Group, "interview" | "exchange" | "refusal">> = {
  interviews: "interview",
  exchanges: "exchange",
  refused: "refusal",
};

/** A sent or ended application on one line, its actions behind « ⋯ ». What asks for an answer, or says a
 * failure, shows under it. */
export default function LineRow({
  row,
  group,
  selected,
  onView,
  onDebrief,
  onTrace,
  onStale,
  archiving,
  onArchive,
  onArchiveEnd,
}: {
  row: Row;
  /** The group of the board it is in. */
  group: Group;
  selected: boolean;
  onView: (row: Row, from: HTMLElement) => void;
  /** Opens the panel on the debrief of a round, by its id; from: the button to give the focus back to. */
  onDebrief: (row: Row, round: number, from: HTMLElement | null) => void;
  onTrace: (row: Row) => void;
  onStale: () => void;
  /** Its archive panel is open, under it. */
  archiving: boolean;
  onArchive: () => void;
  onArchiveEnd: (moved: boolean) => void;
}) {
  const { t, lookup, formatTime, formatDay, formatDate } = useSettings();
  const time = useRoundTime();
  const id = row.id;
  const sent = row.state === "sent" || row.state === "refused"; // a refusal does not unsend it
  const going = row.state === "sent" && row.archived_at === null; // neither refused nor archived
  // The furthest a sent application went: an interview, else an exchange.
  const fact = !going ? null : row.interview_at ? "interview" : row.exchange_at ? "exchange" : null;
  // Where a company's reply ended: a refusal, or in process with no round to say where it stands.
  const mark = id === null ? OLD_MARKS[group] : row.state === "refused" ? "refusal" : row.round_position === null ? fact : null;
  const round = currentRound(row);
  const toRecord = row.process === "to_record" ? round : undefined;
  const titleButton = useRef<HTMLButtonElement>(null);
  const [failures, setFailures] = useState<HTMLElement | null>(null);
  const canRescue = id !== null && row.state === "dropped";
  const [confirmRescue, setConfirmRescue] = useState(false);
  // A dropped one says why, one in process where it stands: else the contract type.
  const place =
    row.reasons.map((reason) => lookup(`reason.${reason}`) ?? reason).join(", ") ||
    (going && row.round_position !== null
      ? t("rounds.position", { n: row.round_position, count: row.round_count })
      : fact
        ? t(`applications.${fact}`)
        : row.contract_type && t(`contract.${row.contract_type}`));
  const noted = fact === "interview" ? row.interview_at : row.exchange_at;
  const when =
    row.process === "waiting" || row.process === "to_schedule"
      ? t(`rounds.process.${row.process}`)
      : row.process
        ? round && time(round)
        : fact && noted
          ? t(fact === "interview" ? "applications.noted_on" : "applications.since", { day: formatDay(noted) })
          : row.sent_on
            ? formatDay(row.changed_at) // an old workflow row: Notion gives a day, no time
            : formatTime(row.changed_at);

  return (
    <li
      id={id === null ? undefined : `application-${id}`}
      aria-current={selected ? "true" : undefined}
      className={`flex flex-wrap items-center gap-x-3 rounded-block bg-surface px-3 py-2 ${selected ? "ring-2 ring-link" : ""}`}
    >
      <FailureSlot.Provider value={failures}>
        {/* Never wraps: in a narrow column, the texts are cut, all but the date. */}
        <div className="flex min-w-0 basis-full items-center gap-2 [&_summary]:border-transparent [&_summary]:px-3">
          <Logo card={row} className="size-9 shrink-0 rounded-xl" />
          <span title={row.company} className="w-40 min-w-12 truncate text-sm font-semibold text-link">{row.company}</span>
          <h3 className="min-w-24 flex-1 font-semibold">
            {id !== null && sent ? (
              <button
                ref={titleButton}
                type="button"
                title={row.title}
                onClick={(event) => onView(row, event.currentTarget)}
                className="block min-h-11 w-full cursor-pointer truncate text-left hover:underline focus-visible:outline-2 focus-visible:outline-link"
              >
                {row.title}
              </button>
            ) : (
              <span title={row.title} className="block min-h-11 truncate leading-11">{row.title}</span>
            )}
          </h3>
          {id !== null && toRecord && (
            <RoundButton id={id} round={toRecord} status="done" onDone={onStale} onMarked={() => onDebrief(row, toRecord.id, titleButton.current)} />
          )}
          {/* Fixed widths, the place kept even empty: the columns line up from one row to the next. */}
          {mark ? (
            <span className="w-28 min-w-0 text-center">
              <ReplyMark kind={mark} />
            </span>
          ) : (
            <span title={place || undefined} className={`w-28 min-w-0 truncate text-sm ${fact ? "rounded-pill bg-raised px-3 py-1 text-center font-semibold text-link" : "text-muted"}`}>
              {place}
            </span>
          )}
          {/* Wraps, never cut: a round's time range or deadline is longer than the column. */}
          <time dateTime={row.changed_at} className={`w-40 text-right text-sm ${row.process === "upcoming" || row.process === "to_record" ? "font-semibold" : "text-muted"}`}>
            {when}
          </time>
          <MoreMenu label={t("applications.more")}>
            {canRescue && !confirmRescue && (
              <button type="button" onClick={() => setConfirmRescue(true)} className={button}>
                {t("applications.rescue.open")}
              </button>
            )}
            {id !== null && sent && (
              <>
                {going && row.rounds.length === 0 && <InterviewButton id={id} recorded={row.interview_at !== null} onDone={onStale} />}
                {going && row.interview_at === null && <ExchangeButton id={id} recorded={row.exchange_at !== null} onDone={onStale} />}
                <RefusalButton id={id} refused={row.state === "refused"} onDone={onStale} />
                {row.state === "sent" && <ArchiveButton id={id} archived={!going} open={archiving} onOpen={onArchive} onDone={onStale} />}
              </>
            )}
            <hr className="border-border first:hidden" />
            <RowLinks row={row} formUrl={row.form_url} onTrace={onTrace} />
          </MoreMenu>
        </div>
        {row.state === "sent" && <RefusalNote row={row} onDone={onStale} />}
        {row.answer_late && <p className="basis-full text-sm text-muted">{t("rounds.hint.answer_late", { day: formatDate(row.answer_late) })}</p>}
        <DuplicateLine row={row} />
        {id !== null && going && archiving && <ArchivePanel id={id} inProcess={fact !== null} onEnd={onArchiveEnd} />}
        {canRescue && confirmRescue && (
          <ConfirmPanel kind="rescue" call={() => api.rescueApplication(id)} onDone={onStale} onCancel={() => setConfirmRescue(false)} />
        )}
        {/* The menu hides its content once closed: a failure of one of its actions shows here. */}
        <div ref={setFailures} className="basis-full empty:hidden" />
      </FailureSlot.Provider>
    </li>
  );
}
