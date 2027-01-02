import { useCallback, useEffect, useRef, useState, type KeyboardEvent } from "react";
import { api, type FormReview, type ReviewedField, type Row } from "../api";
import ArchiveButton from "../applications/ArchiveButton";
import ArchivePanel from "../applications/ArchivePanel";
import ExchangeButton from "../shared/ExchangeButton";
import FastApplyMark from "../shared/FastApplyMark";
import InterviewButton from "../shared/InterviewButton";
import Paragraphs from "../shared/Paragraphs";
import PdfDialog from "../shared/PdfDialog";
import RefusalButton from "../shared/RefusalButton";
import RefusalNote from "../applications/RefusalNote";
import { CompanyLine } from "../shared/ReviewCard";
import Rounds from "./Rounds";
import { FieldList, PdfCard, Questions, SentFields, type Slot } from "./SentParts";
import { serverMessage } from "../shared/lib/server-message";
import { useSettings } from "../shared/lib/settings";
import { button } from "../shared/lib/styles";

type Tab = "rounds" | "answers" | "cv" | "letter" | "fields" | "capture";

const asText = (value: ReviewedField["value"]) => (Array.isArray(value) ? value.join(", ") : (value ?? ""));

/** What a sent application shows, tab by tab: from the fields filled for one sent by applAI, from what
 * was kept for one sent outside it, which has no fields. */
function contents(review: FormReview) {
  const outside = review.answers !== null || review.fields.length === 0;
  // A field changed in Chrome before the send shows the value sent; none read: the value filled.
  const sent = (field: ReviewedField) =>
    review.send_corrections.find((c) => c.label === field.label && c.sent !== null)?.sent ?? asText(field.value);
  const drafted = (kind: ReviewedField["drafted"]) => review.fields.filter((field) => field.drafted === kind);
  const files: Slot[] = outside
    ? review.sent_files
    : review.fields.flatMap((field) => (field.file.length > 0 ? field.slots : []));
  // An attached letter is shown as its PDF; one pasted in the form, as its text.
  const letter = files.includes("cover_letter")
    ? null
    : outside ? (review.answers?.letter ?? null) : (drafted("letter").map(sent).find(Boolean) ?? null);
  const questions = outside
    ? (review.answers?.questions ?? [])
    : drafted("question").map((field) => ({ label: field.label, answer: sent(field) }));
  const others = review.fields
    .filter((field) => !field.drafted && field.slots.length === 0)
    .map((field) => ({ label: field.label, value: sent(field) || field.file.join(", "), unfilled: field.unfilled }));
  const hasFields = outside ? (review.answers?.fields.length ?? 0) + (review.answers?.notes.length ?? 0) > 0 : others.length > 0;
  const tabs: Tab[] = [
    ...(questions.length > 0 ? ["answers" as const] : []),
    ...(files.includes("cv") ? ["cv" as const] : []),
    ...(files.includes("cover_letter") || letter ? ["letter" as const] : []),
    ...(hasFields ? ["fields" as const] : []),
    ...(review.has_screenshot ? ["capture" as const] : []),
  ];
  return { outside, files, letter, questions, others, tabs };
}

/** The panel at the right of the board (under it on a phone) for a sent application: its interview rounds,
 * its answers, CV, letter, fields and the screenshot taken before sending, one tab each, « Entretien », « Échange », « Refus » and « Archiver » or their undo
 * (onChanged: the board loads again). debrief: the round whose debrief is open in the first tab, by its id.
 * A new key reloads it (a failed load tries again). */
export default function SentPanel({ row, debrief, onDebrief, onClose, onChanged, archiving, onArchive, onArchiveEnd }: {
  row: Row; debrief: number | null; onDebrief: (round: number | null) => void; onClose: () => void; onChanged: () => void;
  archiving: boolean; onArchive: () => void; onArchiveEnd: (moved: boolean) => void;
}) {
  const { t, lookup, formatTime, formatDay } = useSettings();
  const id = row.id as number;
  const going = row.state === "sent" && row.archived_at === null; // neither refused nor archived
  const archived = row.state === "sent" && !going;
  const [review, setReview] = useState<FormReview | null>(null);
  const [failed, setFailed] = useState(false);
  const [selected, setSelected] = useState<Tab | null>(row.rounds.length > 0 ? "rounds" : null);
  const [shownDebrief, setShownDebrief] = useState(debrief);
  if (shownDebrief !== debrief) { // opened from the row while another tab is read
    setShownDebrief(debrief);
    if (debrief !== null) setSelected("rounds");
  }
  // The PDF shown in a dialog, and the button to give the focus back to.
  const [preview, setPreview] = useState<{ slot: Slot; name: string } | null>(null);
  const from = useRef<HTMLElement | null>(null);
  const closeButton = useRef<HTMLButtonElement>(null);
  const closePreview = useCallback(() => {
    setPreview(null);
    from.current?.focus();
  }, []);

  useEffect(() => {
    let current = true;
    api.formReview(id).then(
      (loaded) => current && setReview(loaded),
      () => current && setFailed(true),
    );
    return () => { current = false; };
  }, [id]);

  useEffect(() => closeButton.current?.focus(), []);
  useEffect(() => {
    // The PDF dialog closes with Escape on its own: not the panel behind it.
    const onKey = (event: globalThis.KeyboardEvent) =>
      event.key === "Escape" && !archiving && !document.querySelector('[role="dialog"]') && onClose();
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose, archiving]);

  const shown = review && contents(review);
  // The rounds come with the row: a review that did not load does not hide them.
  const tabs: Tab[] = shown || failed ? ["rounds", ...(shown?.tabs ?? [])] : [];
  const tab = selected && tabs.includes(selected) ? selected : (tabs[1] ?? tabs[0]);
  function move(event: KeyboardEvent, tabs: Tab[], at: number) {
    const step = event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1 : 0;
    if (step === 0) return;
    event.preventDefault();
    const next = tabs[(at + step + tabs.length) % tabs.length] as Tab;
    setSelected(next);
    document.getElementById(`sent-tab-${next}`)?.focus();
  }

  return (
    <aside aria-labelledby="sent-panel-title" className="w-full max-w-130 min-w-0 shrink-0 space-y-4 rounded-block border border-border bg-surface p-5 lg:sticky lg:top-4 lg:w-130">
      <header className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <CompanyLine company={row.company} glassdoor={row.glassdoor} />
          <h2 id="sent-panel-title" className="text-lg font-semibold [overflow-wrap:anywhere]">{row.title}</h2>
          <p className="text-sm text-muted [overflow-wrap:anywhere]">
            {going && row.round_position !== null
              ? t("rounds.header", { n: row.round_position, count: row.round_count })
              : formatTime(row.changed_at)}
          </p>
          {review?.fast_apply_at && review.fast_apply_stopped === null && (
            <p className="mt-1 flex items-center gap-1.5 text-sm font-semibold text-link">
              <FastApplyMark />
              {t("validation.sent_by_fast_apply")}
            </p>
          )}
          {/* The company's acknowledgment of receipt, read in a mail: a fact, not a stage. */}
          {row.acknowledged_at && (
            <p className="text-sm text-muted">{t("applications.acknowledged", { day: formatDay(row.acknowledged_at) })}</p>
          )}
          {row.exchange_at && <p className="text-sm text-muted">{t("applications.exchanged", { day: formatDay(row.exchange_at) })}</p>}
          {row.interview_at && row.rounds.length === 0 && (
            <p className="text-sm text-muted">{t("applications.interviewed", { day: formatDay(row.interview_at) })}</p>
          )}
          {row.state === "refused" && <RefusalNote row={row} onDone={onChanged} />}
          {archived && row.archived_at && (
            <p className="text-sm text-muted">
              {[t("applications.archived_on", { day: formatDay(row.archived_at) }), ...row.reasons.map((reason) => lookup(`reason.${reason}`) ?? reason)].join(" · ")}
            </p>
          )}
          {archived && row.note && <p className="text-sm whitespace-pre-line text-muted [overflow-wrap:anywhere]">{row.note}</p>}
          <div className="mt-2 flex flex-wrap items-center gap-3">
            {going && row.rounds.length === 0 && <InterviewButton id={id} recorded={row.interview_at !== null} onDone={onChanged} />}
            {going && row.interview_at === null && <ExchangeButton id={id} recorded={row.exchange_at !== null} onDone={onChanged} />}
            <RefusalButton id={id} refused={row.state === "refused"} onDone={onChanged} />
            {row.state === "sent" && <ArchiveButton id={id} archived={archived} open={archiving} onOpen={onArchive} onDone={onChanged} />}
          </div>
        </div>
        <button ref={closeButton} type="button" aria-label={t("validation.preview.close")} onClick={onClose} className={`${button} px-4`}>
          <svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" className="size-5">
            <path d="M6 6l12 12M18 6L6 18" />
          </svg>
        </button>
      </header>

      {going && archiving && <ArchivePanel id={id} inProcess={row.interview_at !== null || row.exchange_at !== null} onEnd={onArchiveEnd} />}

      {review?.send_read_error && (
        <p role="note" className="text-sm text-unknown">{serverMessage(review.send_read_error, lookup)}</p>
      )}
      {failed && <p role="alert" className="text-sm text-minus">{t("validation.error")}</p>}
      {tab && (
        <>
          <div role="tablist" aria-label={t("validation.sent.tabs")} className="flex flex-wrap gap-2 border-b border-border pb-2">
            {tabs.map((name, at) => (
              <button
                key={name} id={`sent-tab-${name}`} type="button" role="tab" aria-selected={name === tab}
                aria-controls="sent-tabpanel" tabIndex={name === tab ? 0 : -1}
                onClick={() => setSelected(name)} onKeyDown={(event) => move(event, tabs, at)}
                className={`min-h-11 cursor-pointer rounded-pill px-4 font-semibold focus-visible:outline-2 focus-visible:outline-link ${name === tab ? "bg-raised text-link" : "text-muted hover:bg-raised"}`}
              >
                {t(`validation.sent.tab.${name}`, { n: shown?.questions.length ?? 0 })}
              </button>
            ))}
          </div>
          <div role="tabpanel" id="sent-tabpanel" aria-labelledby={`sent-tab-${tab}`} className="space-y-4">
            {/* Mounted under every tab: a round being typed stays while the candidate reads another. */}
            <div hidden={tab !== "rounds"}><Rounds row={row} debrief={debrief} onDebrief={onDebrief} onChanged={onChanged} /></div>
            {tab === "answers" && shown && <Questions questions={shown.questions} />}
            {(tab === "cv" || (tab === "letter" && shown?.letter === null)) && (
              <PdfCard
                id={id} slot={tab === "cv" ? "cv" : "cover_letter"}
                onFullScreen={(slot, name, opener) => { from.current = opener; setPreview({ slot, name }); }}
              />
            )}
            {tab === "letter" && shown && shown.letter !== null && (
              <Paragraphs text={shown.letter} className="max-h-110 overflow-auto rounded-block bg-raised p-4 text-sm" />
            )}
            {tab === "fields" && shown && (shown.outside && review.answers ? <SentFields answers={review.answers} /> : <FieldList fields={shown.others} />)}
            {tab === "capture" && (
              <img src={`/api/applications/${id}/screenshot`} alt={t("validation.screenshot.alt")} className="w-full rounded-block border border-border" />
            )}
          </div>
        </>
      )}
      {preview && <PdfDialog id={id} slot={preview.slot} name={preview.name} onClose={closePreview} />}
    </aside>
  );
}
