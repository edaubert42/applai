import { useRef, useState } from "react";
import { ApiError, api, type Cause, type RetryStage, type Row } from "../api";
import ConfirmPanel from "./ConfirmPanel";
import DropPanel from "./DropPanel";
import ExchangeButton from "../shared/ExchangeButton";
import FastApplyMark from "../shared/FastApplyMark";
import FormUrlPaste from "./FormUrlPaste";
import InterviewButton from "../shared/InterviewButton";
import Mark from "../shared/Mark";
import MoreMenu from "./MoreMenu";
import { reloadExtension } from "../shared/ReloadExtension";
import { Logo, RowCompany } from "../shared/ReviewCard";
import RefusalButton from "../shared/RefusalButton";
import RefusalNote from "./RefusalNote";
import RoundButton from "../sent/RoundButton";
import RoundProgress from "./RoundProgress";
import { currentRound } from "../shared/lib/rounds";
import { useSettings } from "../shared/lib/settings";
import { serverMessage } from "../shared/lib/server-message";
import Steps from "./Steps";
import { button } from "../shared/lib/styles";

const CHECKABLE = ["reviewed", "form_checked", "validated"];
// The states whose form can be read again (applai.orchestrator.READ_AGAIN_STATES).
const READ_AGAIN = ["drafted", "answers_checked", "filled", "reviewed"];

export default function ApplicationRow({
  row,
  yourTurn,
  extensionConnected,
  onCorrect,
  onValidate,
  onView,
  onDebrief,
  selected,
  onTrace,
  onStale,
  dropping,
  away,
  onDrop,
  onDropEnd,
}: {
  row: Row;
  yourTurn: boolean;
  extensionConnected: boolean;
  onCorrect: (row: Row) => void;
  onValidate: (row: Row) => void;
  onView: (row: Row, from: HTMLElement) => void;
  /** Opens the panel on the debrief of a round, by its id; from: the button to give the focus back to. */
  onDebrief: (row: Row, round: number, from: HTMLElement | null) => void;
  selected: boolean;
  onTrace: (row: Row) => void;
  onStale: () => void;
  dropping: boolean;
  /** The row is under a toggle that is not chosen. */
  away: boolean;
  onDrop: () => void;
  /** The panel closes: dropped is true once the application moved, the board loads again. */
  onDropEnd: (dropped: boolean) => void;
}) {
  const { t, lookup, formatTime, language } = useSettings();
  const notionOnly = row.id === null;
  // An application's state is translated; a Notion status stays as written.
  const state = notionOnly ? row.state : row.state && (lookup(`applications.state.${row.state}`) ?? row.state);
  const day = (at: string) => new Date(at).toLocaleDateString(language, { day: "numeric", month: "short" });
  const method =
    row.by_hand_at !== null
      ? "by_hand"
      : notionOnly || row.sent_outside
      ? "outside"
      : row.copilot_at !== null
        ? "copilot"
        : row.fast_apply_at !== null
          ? "fast_apply"
          : "applai";
  const pill = "rounded-pill bg-raised px-3 py-1 text-sm";
  // The form's URL the finder recorded, or the one the candidate pasted since.
  const [savedFormUrl, setSavedFormUrl] = useState<string | null>(null);
  const formUrl = savedFormUrl ?? row.form_url;
  // The error is the row's until the row shows the pasted URL: its own read may then fail, and say so.
  const pastedUrl = savedFormUrl !== null && savedFormUrl !== row.form_url;
  const formError = pastedUrl ? null : row.form_url_error;
  const id = row.id;
  // A form on a site outside the extension's list: keep its URL and offer manual steps.
  const notAllowed = row.state === "created" && formError === "form_not_allowed";
  // A send that failed: the gate is the candidate's again, with the failure in its place.
  const sendError = row.state === "validated" ? row.send_error : null;
  // The one thing that blocks the row: the Chrome line of a fill whose extension is not there, else the
  // server's cause (the first of the table's), none once a URL was pasted. It shows instead of the spinner
  // and of the gate, and no error code of the row: the Trace has them.
  const cause: Cause | "chrome" | null =
    row.state === "answers_checked" && !extensionConnected ? "chrome" : pastedUrl ? null : (row.cause?.code ?? null);
  const hasError = cause !== null;
  // The form and « J’ai postulé » sit on the row, not behind « ⋯ », for a candidate who goes on by hand.
  const byHand = notAllowed || sendError !== null;
  // The stage the candidate can start again: the one whose error the row has; none by hand, as no agent runs on it.
  const retry: RetryStage | null =
    row.by_hand_at !== null
      ? null
      : row.state === "created" && (row.form_agent_error === "form_agent_sign_in" || row.form_agent_error === "form_agent_captcha")
      ? "resume" // the candidate is through: the reader goes on in its tab
      : row.state === "created" && row.form_agent_error !== null
        ? "capture"
        : row.state === "form_captured" && (row.draft_error !== null || (cause === "step_failed" && (row.fill_error !== null || formError !== null)))
          ? "draft" // an old fill or page error is no stage of its own here: the next one is drafting
          : row.state === "answers_checked" && (row.fill_error !== null || (cause === "step_failed" && formError !== null))
            ? "fill"
            : row.state === "filled" && row.review_error !== null
              ? "review"
              : null;
  // A sign-in page: « Ouvrir l'onglet » takes the candidate to the site, then « Reprendre » goes on.
  const [tabOpened, setTabOpened] = useState(false);
  const openTab = cause === "sign_in" && (retry === null || !tabOpened);
  // A copilot tab that left its site, or that Chrome never listed for the reader: « Réessayer » runs the agent
  // again in that tab. The reader's reason closes a row too: the page may have shown a passing error, so the read can run
  // again; a site that closed its offer is final.
  const retried = cause === "step_failed" || cause === "tab_left" || cause === "tab_unusable" || (cause === "closed" && !row.offer_closed && retry === "capture");
  const canRetry = retry !== null && (retried || cause === "captcha" || (cause === "sign_in" && tabOpened));
  const causeLine =
    cause === "questions_missing" || cause === "sentences_flagged"
      ? t(`applications.cause.${cause}.${row.cause?.count === 1 ? "one" : "other"}`, { n: row.cause?.count ?? 0 })
      : cause === "closed"
        ? (row.form_agent_reason ?? t("applications.offer_closed"))
        : cause === "cap"
          ? row.waiting_on && t(`applications.agent.waiting_on.${row.waiting_on.cap}`, { n: row.waiting_on.count, max: row.waiting_on.max })
          : cause && t(`applications.cause.${cause}`);
  // The gate the candidate is at, for an application whose next move is theirs.
  const next = !notionOnly && row.state ? lookup(`applications.next.${row.state}`) : undefined;
  const showsNext = !hasError && !row.running && next !== undefined; // its "À vous : …" says whose turn
  // A created card offers it while nothing else blocks it: a URL kept may be the offer's page, not its form.
  // The reader's reason closes a row too (no form behind « Postuler »): only an offer the site closed is final.
  // Never by hand: no agent reads its form.
  const canPaste =
    id !== null &&
    row.by_hand_at === null &&
    row.state === "created" &&
    (cause === null || cause === "no_form" || cause === "step_failed" || (cause === "closed" && !row.offer_closed));
  const sent = row.state === "sent" || row.state === "refused"; // a refusal does not unsend it
  // The furthest a sent application went: an interview, else an exchange.
  const fact = row.state !== "sent" ? null : row.interview_at ? "interview" : row.exchange_at ? "exchange" : null;
  const toRecord = row.process === "to_record" ? currentRound(row) : undefined; // its line names « Fait »
  const viewButton = useRef<HTMLButtonElement>(null);
  const canDrop = id !== null && !sent && row.state !== "dropped";
  const [retryBusy, setRetryBusy] = useState(false);
  const [retryFailed, setRetryFailed] = useState(false);
  // The detail of a 409 on « Reprendre »: why the API refused, shown instead of the generic failure.
  const [refusal, setRefusal] = useState<string | null>(null);
  // « J'ai postulé »: asked first, as a send cannot be taken back (ADR 0003).
  const [confirmSent, setConfirmSent] = useState(false);
  // « Repêcher »: asked first; the application goes back to its stage before the drop.
  const canRescue = id !== null && row.state === "dropped";
  const [confirmRescue, setConfirmRescue] = useState(false);
  // « Relire le formulaire »: asked first, never on copilot, by hand, or while an agent works on it.
  const readable = id !== null && row.state !== null && READ_AGAIN.includes(row.state);
  const canReadAgain = readable && row.copilot_at === null && row.by_hand_at === null && row.running === null;
  const [confirmRead, setConfirmRead] = useState(false);
  const reading = readable && row.running === "form_reader"; // a read again: a cause does not hide it
  // A read that failed blocks nothing, so it is no cause: the card says why, in its own line.
  const readError = readable && !reading ? row.form_agent_error : null;
  const readErrorLine =
    readError &&
    (row.form_agent_reason ??
      (readError === "form_agent_failed" ? null : lookup(`message.${readError}`)) ??
      t("applications.read_again.read_failed"));
  // Fast apply is turned off while no send is queued (ADR 0012): the API answers 409 once one is.
  const canCancelFastApply = canDrop && row.fast_apply_at !== null && !(row.state === "validated" && row.send_authorized);
  const [cancelBusy, setCancelBusy] = useState(false);
  const [cancelFailed, setCancelFailed] = useState(false);

  function cancelFastApply(id: number) {
    if (cancelBusy) return; // clicked again while the call is on its way
    setCancelBusy(true);
    setCancelFailed(false);
    api.cancelFastApply(id).then(
      () => {
        setCancelBusy(false);
        onStale(); // the board shows the row without fast apply
      },
      (error: unknown) => {
        setCancelBusy(false);
        setCancelFailed(true);
        // 409: the send was queued meanwhile; the board shows it.
        if (error instanceof ApiError && error.status === 409) onStale();
      },
    );
  }

  function retryStage(id: number, stage: RetryStage) {
    if (retryBusy) return; // clicked again while the retry is on its way
    setRetryBusy(true);
    setRetryFailed(false);
    setRefusal(null);
    api.retryStage(id, stage).then(
      () => {
        setRetryBusy(false);
        onStale(); // 202: the board shows the agent running
      },
      (error: unknown) => {
        setRetryBusy(false);
        // 409: the application moved on meanwhile; the board shows where it stands.
        if (error instanceof ApiError && error.status === 409) {
          if (stage === "resume" && typeof error.detail === "string") setRefusal(error.detail);
          onStale();
        } else setRetryFailed(true);
      },
    );
  }

  return (
    <li
      aria-current={selected ? "true" : undefined}
      className={`flex flex-wrap items-center gap-4 rounded-block bg-surface p-4 ${selected ? "ring-2 ring-link" : ""}`}
    >
      <Logo card={row} className="size-10 shrink-0 rounded-xl" />
      <div className="min-w-0 flex-1 basis-60">
        <RowCompany company={row.company} glassdoor={row.glassdoor} />
        <h3 className="mt-0.5 font-semibold [overflow-wrap:anywhere]">{row.title}</h3>
      </div>
      {yourTurn && !showsNext && <span className={`${pill} font-semibold text-link`}>{t("applications.your_turn")}</span>}
      {row.contract_type && <span className={pill}>{t(`contract.${row.contract_type}`)}</span>}
      {method === "fast_apply" ? (
        <span className={`${pill} flex items-center gap-1.5 text-link`}>
          <FastApplyMark />
          {t("applications.fast_apply.mark")}
        </span>
      ) : (
        <span className={`${pill} text-muted`}>{t(`applications.method.${method}`)}</span>
      )}
      {/* With a round, its rank says more than « Entretien »; a refusal keeps its own pill beside it. */}
      {state && !(fact && row.round_position !== null) && <span className={pill}>{fact ? t(`applications.${fact}`) : state}</span>}
      {row.round_position !== null && (
        <span className={`${pill} text-link`}>{t("rounds.position", { n: row.round_position, count: row.round_count })}</span>
      )}
      {(!hasError || reading) && row.running && row.agent_state !== "running" && (
        <span role="status" className={`${pill} flex items-center gap-2`}>
          {/* motion-safe: the spin stops with prefers-reduced-motion */}
          <Mark className="size-5 motion-safe:animate-spin" />
          {lookup(`applications.running.${row.running}`) ?? row.running}
        </span>
      )}
      {/* The agent filling in Chrome: its state replaces the spinner's words while it runs. */}
      {!hasError && row.agent_state && (
        <span role={row.agent_state === "running" ? "status" : undefined} className={`${pill} flex items-center gap-2`}>
          {row.agent_state === "running" && <Mark className="size-5 motion-safe:animate-spin" />}
          {row.agent_state === "waiting" && row.waiting_on
            ? t(`applications.agent.waiting_on.${row.waiting_on.cap}`, { n: row.waiting_on.count, max: row.waiting_on.max })
            : t(`applications.agent.${row.agent_state}`)}
        </span>
      )}
      {showsNext && <span className={`${pill} text-link`}>{next}</span>}
      {row.reasons.map((reason) => (
        <span key={reason} className={`${pill} text-muted`}>
          {lookup(`reason.${reason}`) ?? reason}
        </span>
      ))}
      {row.tab_open !== null && (
        <span className={`${pill} ${row.tab_open ? "text-plus" : "text-muted"}`}>
          {t(row.tab_open ? "applications.tab.open" : "applications.tab.closed")}
        </span>
      )}
      <time dateTime={row.changed_at} className="text-sm text-muted">
        {formatTime(row.changed_at)}
      </time>
      {!notionOnly && row.state && !sent && <Steps state={row.state} />}
      {row.fast_apply_stopped && (
        <p role="note" className="basis-full rounded-block border border-unknown-border bg-unknown-bg px-3 py-2 text-sm text-unknown">
          {t("applications.fast_apply.stopped", {
            reason: lookup(`fast_apply.stopped.${row.fast_apply_stopped}`) ?? row.fast_apply_stopped,
          })}
        </p>
      )}
      {/* The company's acknowledgment of receipt, read in a mail: a fact, not a stage. */}
      {row.acknowledged_at && (row.state === "sent" || row.state === "refused") && (
        <p className="basis-full text-sm text-muted">
          {t("applications.acknowledged", { day: day(row.acknowledged_at) })}
        </p>
      )}
      {row.exchange_at && sent && (
        <p className="basis-full text-sm text-muted">{t("applications.exchanged", { day: day(row.exchange_at) })}</p>
      )}
      {row.rounds.length > 0 && <RoundProgress row={row} />}
      {row.interview_at && sent && row.rounds.length === 0 && (
        <p className="basis-full text-sm text-muted">{t("applications.interviewed", { day: day(row.interview_at) })}</p>
      )}
      <RefusalNote row={row} onDone={onStale} />
      {row.duplicate_of && (
        <p className="basis-full text-sm text-muted">
          {t("applications.duplicate_of", { title: row.duplicate_of.title, company: row.duplicate_of.company })}
        </p>
      )}
      {causeLine && (
        <p role={cause === "cap" ? "status" : "alert"} className={`basis-full text-sm ${cause === "cap" ? "text-muted" : "text-minus"}`}>
          {causeLine}
        </p>
      )}
      {readErrorLine && (
        <p role="alert" className="basis-full text-sm text-minus">
          {readErrorLine}
        </p>
      )}
      {canReadAgain && row.lists_without_choices > 0 && (
        <p role="note" className="basis-full rounded-block border border-unknown-border bg-unknown-bg px-3 py-2 text-sm text-unknown">
          {t(`applications.read_again.lists.${row.lists_without_choices === 1 ? "one" : "other"}`, { n: row.lists_without_choices })}
        </p>
      )}
      {/* One row of buttons on every card: the current step's actions, then « ⋯ » at its right end. */}
      <div className="flex basis-full flex-wrap items-center gap-3">
        {row.id !== null && row.state === "drafted" && (
          <button type="button" onClick={() => onCorrect(row)} className={button}>
            {t("correct.open")}
          </button>
        )}
        {id !== null && sent && (
          <>
            {toRecord && (
              <RoundButton id={id} round={toRecord} status="done" onDone={onStale} onMarked={() => onDebrief(row, toRecord.id, viewButton.current)} />
            )}
            <button ref={viewButton} type="button" onClick={(event) => onView(row, event.currentTarget)} className={button}>
              {t("validation.open_sent")}
            </button>
            {row.state === "sent" && row.rounds.length === 0 && <InterviewButton id={id} recorded={row.interview_at !== null} onDone={onStale} />}
            {row.state === "sent" && row.interview_at === null && <ExchangeButton id={id} recorded={row.exchange_at !== null} onDone={onStale} />}
            <RefusalButton id={id} refused={row.state === "refused"} onDone={onStale} />
          </>
        )}
        {row.id !== null && row.state !== null && CHECKABLE.includes(row.state) && (
          <button type="button" onClick={() => onValidate(row)} className={button}>
            {t("validation.open")}
          </button>
        )}
        {canRescue && !confirmRescue && (
          <button type="button" onClick={() => setConfirmRescue(true)} className={button}>
            {t("applications.rescue.open")}
          </button>
        )}
        {id !== null && canCancelFastApply && (
          <button type="button" disabled={cancelBusy} onClick={() => cancelFastApply(id)} className={button}>
            {t("applications.fast_apply.cancel")}
          </button>
        )}
        {byHand && formUrl && (
          <a href={formUrl} target="_blank" rel="noopener noreferrer" className={button}>
            {t("applications.form")}
          </a>
        )}
        {byHand && canDrop && !confirmSent && (
          <button type="button" onClick={() => setConfirmSent(true)} className={button}>
            {t("applications.sent_outside.open")}
          </button>
        )}
        {openTab && (
          <a href={formUrl ?? row.url} target="_blank" rel="noopener noreferrer" onClick={() => setTabOpened(true)} className={button}>
            {t("applications.cause.open_tab")}
          </a>
        )}
        {id !== null && retry && canRetry && (
          <button type="button" disabled={retryBusy} onClick={() => retryStage(id, retry)} className={button}>
            {t(retried && retry !== "resume" ? "applications.retry" : "applications.resume")}
          </button>
        )}
        {cause === "closed" && canDrop && !dropping && (
          <button type="button" onClick={onDrop} className={button}>
            {t("validation.drop")}
          </button>
        )}
        {cause === "chrome" && (
          <button type="button" onClick={reloadExtension} className={button}>
            {t("services.reload")}
          </button>
        )}
        <MoreMenu label={t("applications.more")}>
          <a href={row.url} target="_blank" rel="noreferrer" className={button}>
            {t("applications.offer")}
          </a>
          {formUrl && !byHand && (
            <a href={formUrl} target="_blank" rel="noreferrer" className={button}>
              {t("applications.form")}
            </a>
          )}
          {row.id !== null && (
            <button type="button" onClick={() => onTrace(row)} className={button}>
              {t("trace.open")}
            </button>
          )}
          {canReadAgain && !confirmRead && (
            <button type="button" onClick={() => setConfirmRead(true)} className={button}>
              {t("applications.read_again.open")}
            </button>
          )}
          {canDrop && !confirmSent && !byHand && (
            <button type="button" onClick={() => setConfirmSent(true)} className={button}>
              {t("applications.sent_outside.open")}
            </button>
          )}
          {canDrop && !dropping && cause !== "closed" && (
            <button type="button" onClick={onDrop} className={button}>
              {t("validation.drop")}
            </button>
          )}
        </MoreMenu>
      </div>
      {canDrop && dropping && <DropPanel id={id} offerClosed={row.offer_closed} away={away} onEnd={onDropEnd} />}
      {cancelFailed && (
        <p role="alert" className="basis-full text-sm text-minus">
          {t("decision.error")}
        </p>
      )}
      {canDrop && confirmSent && (
        <ConfirmPanel kind="sent_outside" call={() => api.markSentOutside(id)} onDone={onStale} onCancel={() => setConfirmSent(false)} />
      )}
      {canRescue && confirmRescue && (
        <ConfirmPanel kind="rescue" call={() => api.rescueApplication(id)} onDone={onStale} onCancel={() => setConfirmRescue(false)} />
      )}
      {canReadAgain && confirmRead && (
        <ConfirmPanel
          kind="read_again"
          call={() => api.readAgain(id)}
          onDone={() => {
            setConfirmRead(false); // the state stays: the question would show again after the read
            onStale();
          }}
          onCancel={() => setConfirmRead(false)}
        />
      )}
      {(retryFailed || refusal !== null) && (
        <p role="alert" className="basis-full text-sm text-minus">
          {refusal === null ? t("applications.retry_failed") : serverMessage(refusal, lookup)}
        </p>
      )}
      {id !== null && <FormUrlPaste id={id} open={canPaste} onSaved={setSavedFormUrl} onStale={onStale} />}
    </li>
  );
}
