import { useState } from "react";
import { ApiError, api, type Cause, type Row } from "../api";
import ConfirmPanel from "./ConfirmPanel";
import DropPanel from "./DropPanel";
import FormUrlPaste from "./FormUrlPaste";
import Mark from "../shared/Mark";
import MoreMenu from "./MoreMenu";
import { reloadExtension } from "../shared/ReloadExtension";
import { Logo } from "../shared/ReviewCard";
import { RowLinks } from "./RowParts";
import { useDemo } from "../shared/lib/demo";
import { useSettings } from "../shared/lib/settings";
import { serverMessage } from "../shared/lib/server-message";
import Steps from "./Steps";
import { button } from "../shared/lib/styles";

const CHECKABLE = ["reviewed", "form_checked", "validated"];
// The states whose form can be read again (applai.orchestrator.READ_AGAIN_STATES).
const READ_AGAIN = ["drafted", "answers_checked", "filled", "reviewed"];
// The states a row words its own way (applications.where.*); any other keeps the state's words.
const WHERE: Record<string, string> = { created: "created", drafted: "drafted", filled: "filled", reviewed: "filled", form_checked: "filled" };

/** An application to finalize on one row: where it stands and Resume, the rest behind More actions. */
export default function ApplicationRow({
  row,
  extensionConnected,
  onCorrect,
  onValidate,
  onTrace,
  onStale,
  dropping,
  away,
  onDrop,
  onDropEnd,
}: {
  row: Row;
  extensionConnected: boolean;
  onCorrect: (row: Row) => void;
  onValidate: (row: Row) => void;
  onTrace: (row: Row) => void;
  onStale: () => void;
  dropping: boolean;
  /** The row is under a toggle that is not chosen. */
  away: boolean;
  onDrop: () => void;
  /** The panel closes: dropped is true once the application moved, the board loads again. */
  onDropEnd: (dropped: boolean) => void;
}) {
  const { t, lookup, formatTime } = useSettings();
  const demo = useDemo();
  const notionOnly = row.id === null;
  // The form's URL the finder recorded, or the one the candidate pasted since.
  const [savedFormUrl, setSavedFormUrl] = useState<string | null>(null);
  const formUrl = savedFormUrl ?? row.form_url;
  // The error is the row's until the row shows the pasted URL: its own read may then fail, and say so.
  const pastedUrl = savedFormUrl !== null && savedFormUrl !== row.form_url;
  const id = row.id;
  // A send that failed: the gate is the candidate's again, with the failure in its place.
  const sendError = row.state === "validated" ? row.send_error : null;
  // The one thing that blocks the row: a closed offer, whatever else; the Chrome line of a fill whose extension is
  // not there; else the server's cause (the first of the table's), none once a URL was pasted.
  const cause: Cause | "chrome" | null = row.offer_closed
    ? "closed"
    : row.state === "answers_checked" && !extensionConnected
      ? "chrome"
      : pastedUrl
        ? null
        : (row.cause?.code ?? null);
  const causeLine =
    cause === "questions_missing" || cause === "sentences_flagged"
      ? t(`applications.cause.${cause}.${row.cause?.count === 1 ? "one" : "other"}`, { n: row.cause?.count ?? 0 })
      : cause === "closed"
        ? ((row.offer_closed ? null : row.form_agent_reason) ?? t("applications.offer_closed"))
        : cause === "cap"
          ? row.waiting_on && t(`applications.agent.waiting_on.${row.waiting_on.cap}`, { n: row.waiting_on.count, max: row.waiting_on.max })
          : cause && t(`applications.cause.${cause}`);
  // A created card offers it while nothing else blocks it: a URL kept may be the offer's page, not its form.
  // The reader's reason closes a row too (no form behind « Postuler »): only an offer the site closed is final.
  // Never by hand: no agent reads its form.
  const canPaste =
    id !== null &&
    row.by_hand_at === null &&
    row.state === "created" &&
    (cause === null || cause === "no_form" || cause === "step_failed" || (cause === "closed" && !row.offer_closed));
  const sent = row.state === "sent" || row.state === "refused"; // a refusal does not unsend it
  const canDrop = id !== null && !sent && row.state !== "dropped";
  const canAskForTab = canDrop && !row.offer_closed && row.state !== "validated";
  const [asking, setAsking] = useState(false);
  // Why the last Resume did not go through: the extension not there, a refusal's code, or "".
  const [askStopped, setAskStopped] = useState<"offline" | { code: string } | null>(null);
  // « J'ai postulé »: asked first, as a send cannot be taken back (ADR 0003).
  const [confirmSent, setConfirmSent] = useState(false);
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

  // What takes the step's place: why it is blocked, else the agent at work, else where it stands.
  const line = askStopped === "offline" ? t("applications.extension_off") : causeLine;
  const working =
    row.agent_state === "running" ? t("applications.agent.running") : row.running && (lookup(`applications.running.${row.running}`) ?? row.running);
  const showsWorking = working && (!line || reading);
  // A Notion status stays as written.
  const where =
    notionOnly || !row.state
      ? row.state
      : row.state === "validated" && row.send_authorized
        ? t("applications.where.send_queued")
        : (lookup(`applications.where.${WHERE[row.state]}`) ?? lookup(`applications.state.${row.state}`) ?? row.state);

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

  async function askForTab(id: number) {
    if (asking) return; // clicked again while the ask is on its way
    window.postMessage({ type: "applai-panel" }, window.location.origin); // before any await
    setAsking(true);
    setAskStopped(null);
    try {
      // Asked at the click: the board's own answer may be old. The demo has no extension; the API refuses there.
      if (!demo && !(await api.browserStatus()).connected) {
        setAskStopped("offline");
        return;
      }
      await api.askForTab(id);
      window.postMessage({ type: "applai-wake" }, window.location.origin); // the tab opens now
      onStale();
    } catch (error) {
      const detail = error instanceof ApiError && typeof error.detail === "string" ? error.detail : "";
      setAskStopped({ code: detail.startsWith("refused_") ? detail : "" });
      if (error instanceof ApiError && error.status === 409) onStale(); // it may have moved on meanwhile
    } finally {
      setAsking(false);
    }
  }

  return (
    <li id={id === null ? undefined : `application-${id}`} className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-block bg-surface px-3 py-2">
      <div className="flex min-w-0 basis-full flex-wrap items-center gap-3">
        <Logo card={row} className="size-9 shrink-0 rounded-xl" />
        <span title={row.company} className="w-36 min-w-12 truncate text-sm font-semibold text-link">{row.company}</span>
        <div className="min-w-40 flex-1">
          <h3 className="font-semibold [overflow-wrap:anywhere]">{row.title}</h3>
          <time dateTime={row.changed_at} className="text-sm text-muted">
            {formatTime(row.changed_at)}
          </time>
        </div>
        <div className="w-56 space-y-1 text-sm">
          {showsWorking && (
            <p role="status" className="flex items-center gap-2">
              {/* motion-safe: the spin stops with prefers-reduced-motion */}
              <Mark className="size-4 shrink-0 motion-safe:animate-spin" />
              {working}
            </p>
          )}
          {line ? (
            <p role={askStopped !== "offline" && cause === "cap" ? "status" : "alert"} className="text-minus">
              {line}
            </p>
          ) : (
            !showsWorking && <p>{where}</p>
          )}
          {!notionOnly && row.state && <Steps state={row.state} started={row.state !== "created" || Boolean(line || working)} blocked={Boolean(line)} />}
        </div>
        <div className="ml-auto flex flex-wrap items-center gap-2">
          {id !== null && canAskForTab && (
            <button type="button" disabled={asking} onClick={() => askForTab(id)} className={button}>
              {t("applications.resume")}
            </button>
          )}
          {sendError && formUrl && (
            <a href={formUrl} target="_blank" rel="noopener noreferrer" className={button}>
              {t("applications.form")}
            </a>
          )}
          {sendError && canDrop && !confirmSent && (
            <button type="button" onClick={() => setConfirmSent(true)} className={button}>
              {t("applications.sent_outside.open")}
            </button>
          )}
          {row.offer_closed && canDrop && !dropping && (
            <button type="button" onClick={onDrop} className={button}>
              {t("validation.drop")}
            </button>
          )}
          {(cause === "chrome" || askStopped === "offline") && (
            <button
              type="button"
              onClick={() => {
                reloadExtension();
                setAskStopped(null); // the next click asks again whether it is there
              }}
              className={button}
            >
              {t("services.reload")}
            </button>
          )}
          <MoreMenu label={t("applications.more")}>
            {id !== null && row.copilot_at === null && row.state === "drafted" && (
              <button type="button" onClick={() => onCorrect(row)} className={button}>
                {t("correct.open")}
              </button>
            )}
            {id !== null && row.copilot_at === null && row.state !== null && CHECKABLE.includes(row.state) && (
              <button type="button" onClick={() => onValidate(row)} className={button}>
                {t("validation.open")}
              </button>
            )}
            <RowLinks row={row} formUrl={sendError ? null : formUrl} onTrace={onTrace} />
            {canReadAgain && !confirmRead && (
              <button type="button" onClick={() => setConfirmRead(true)} className={button}>
                {t("applications.read_again.open")}
              </button>
            )}
            {canDrop && !confirmSent && !sendError && (
              <button type="button" onClick={() => setConfirmSent(true)} className={button}>
                {t("applications.sent_outside.open")}
              </button>
            )}
            {id !== null && canCancelFastApply && (
              <button type="button" disabled={cancelBusy} onClick={() => cancelFastApply(id)} className={button}>
                {t("applications.fast_apply.cancel")}
              </button>
            )}
            {canDrop && !dropping && !row.offer_closed && (
              <button type="button" onClick={onDrop} className={button}>
                {t("validation.drop")}
              </button>
            )}
          </MoreMenu>
        </div>
      </div>
      {row.fast_apply_stopped && (
        <p role="note" className="basis-full rounded-block border border-unknown-border bg-unknown-bg px-3 py-2 text-sm text-unknown">
          {t("applications.fast_apply.stopped", {
            reason: lookup(`fast_apply.stopped.${row.fast_apply_stopped}`) ?? row.fast_apply_stopped,
          })}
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
      {canDrop && dropping && <DropPanel id={id} offerClosed={row.offer_closed} away={away} onEnd={onDropEnd} />}
      {cancelFailed && (
        <p role="alert" className="basis-full text-sm text-minus">
          {t("decision.error")}
        </p>
      )}
      {canDrop && confirmSent && (
        <ConfirmPanel kind="sent_outside" call={() => api.markSentOutside(id)} onDone={onStale} onCancel={() => setConfirmSent(false)} />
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
      {askStopped !== null && askStopped !== "offline" && (
        <p role="alert" className="basis-full text-sm text-minus">
          {askStopped.code ? serverMessage(askStopped.code, lookup) : t("applications.resume_failed")}
        </p>
      )}
      {id !== null && <FormUrlPaste id={id} open={canPaste} onSaved={setSavedFormUrl} onStale={onStale} />}
    </li>
  );
}
