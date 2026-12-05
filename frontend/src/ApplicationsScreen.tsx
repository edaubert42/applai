import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { ApiError, DROP_REASONS, GROUPS, api, type Applications, type DropReason, type Group, type RetryStage, type Row } from "./api";
import ContractFilter, { matches, useContractChoice } from "./ContractFilter";
import CorrectScreen from "./CorrectScreen";
import DeclinePanel from "./DeclinePanel";
import { useDemo } from "./demo";
import FastApplyMark from "./FastApplyMark";
import FinalValidationScreen from "./FinalValidationScreen";
import Mark from "./Mark";
import { Logo } from "./ReviewCard";
import { LOCK_FAILED, serverMessage } from "./server-message";
import { useSettings, type MessageKey } from "./settings";
import { button } from "./styles";
import TraceScreen from "./TraceScreen";

const CHECKABLE = ["reviewed", "form_checked", "validated"];
const POLL_MS = 4000;
const WORKING_STATES = new Set(["created", "form_captured", "drafted", "answers_checked", "filled", "validated"]);
const MENU_MIN_SPACE = 260;

function isWorking(row: Row): boolean {
  return row.id !== null && (row.running !== null || (row.state !== null && WORKING_STATES.has(row.state)));
}

function formHost(url: string | null): string | null {
  if (!url) return null;
  try {
    return new URL(url).hostname || null;
  } catch {
    return null;
  }
}

/** The five steps of a card's line, each with the states it covers. */
const STEPS = [
  { name: "form", states: ["created", "form_captured"] },
  { name: "texts", states: ["drafted"] },
  { name: "fill", states: ["answers_checked", "filled"] },
  { name: "check", states: ["reviewed", "form_checked"] },
  { name: "send", states: ["validated"] },
] as const;

/** A progress line across the card: dots joined by a line, each step named under its dot. */
function Steps({ state }: { state: string }) {
  const { t } = useSettings();
  const current = STEPS.findIndex((step) => (step.states as readonly string[]).includes(state));
  if (current < 0) return null; // dropped, or a state with no step
  const dot = { done: "size-3.5 bg-plus", current: "size-4 border-[3px] border-link bg-surface", next: "size-3.5 border-2 border-outline bg-surface" };
  return (
    <div className="flex basis-full py-1 text-sm">
      {STEPS.map((step, index) => {
        const status = index < current ? "done" : index === current ? "current" : "next";
        return (
          <span
            key={step.name}
            data-step={status}
            aria-current={status === "current" ? "step" : undefined}
            className={`relative flex flex-1 flex-col items-center gap-1.5 text-center ${status === "current" ? "font-semibold text-link" : "text-muted"}`}
          >
            {index > 0 && (
              <span
                aria-hidden="true"
                data-line={index <= current ? "done" : "next"}
                className={`absolute top-[7px] right-1/2 h-0.5 w-full ${index <= current ? "bg-plus" : "bg-outline"}`}
              />
            )}
            <span aria-hidden="true" className="relative z-10 flex h-4 items-center">
              <span className={`block rounded-full ${dot[status]}`} />
            </span>
            {t(`applications.step.${step.name}`)}
          </span>
        );
      })}
    </div>
  );
}

/**
 * The Applications dashboard, or the Correct screen of the application being corrected.
 * landing: open on the trace of the application waiting for the candidate's texts (the demo's first
 * visit), or on the board when none waits; onLanded says it is done, so a later visit opens the board.
 */
export default function ApplicationsScreen({ landing = false, onLanded }: { landing?: boolean; onLanded?: () => void }) {
  const [correcting, setCorrecting] = useState<Row | null>(null);
  const [validating, setValidating] = useState<Row | null>(null);
  const [tracing, setTracing] = useState<Row | null>(null);
  const [arriving, setArriving] = useState(landing);
  useEffect(() => {
    if (!arriving) return;
    let current = true;
    api.applications().then(
      ({ waiting }) => waiting.find((row) => row.id !== null && row.state === "drafted") ?? null,
      () => null, // the board shows its own error
    ).then((row) => {
      if (!current) return;
      setTracing(row);
      setArriving(false);
      onLanded?.();
    });
    return () => {
      current = false;
    };
  }, [arriving, onLanded]);
  if (arriving) return null;
  // The board loads again each time it comes back, so a closed gate shows in the state.
  if (correcting) {
    const back = () => setCorrecting(null);
    return <CorrectScreen row={correcting} onBack={back} onDone={back} />;
  }
  if (validating) {
    const back = () => setValidating(null);
    return <FinalValidationScreen row={validating} onBack={back} onDone={back} />;
  }
  if (tracing) return <TraceScreen row={tracing} onBack={() => setTracing(null)} />;
  return <Board onCorrect={setCorrecting} onValidate={setValidating} onTrace={setTracing} />;
}

/** Every application in four groups, the latest change first. */
function Board({
  onCorrect,
  onValidate,
  onTrace,
}: {
  onCorrect: (row: Row) => void;
  onValidate: (row: Row) => void;
  onTrace: (row: Row) => void;
}) {
  const { t } = useSettings();
  const [groups, setGroups] = useState<Applications | null>(null);
  const [failed, setFailed] = useState(false);
  const [extensionConnected, setExtensionConnected] = useState(true);
  const demo = useDemo(); // the demo replays its fills: no extension needed
  const [loads, setLoads] = useState(0); // a row found stale asks for the board again
  const reload = useCallback(() => setLoads((count) => count + 1), []);
  // The application whose drop panel is open: one at a time, as the panel listens to the keys.
  const [dropping, setDropping] = useState<number | null>(null);

  useEffect(() => {
    let current = true;
    api.applications().then(
      (loaded) => {
        if (!current) return;
        setGroups(loaded);
        setFailed(false);
      },
      () => current && setFailed(true),
    );
    api.browserStatus().then(
      (status) => current && setExtensionConnected(status.connected),
      () => current && setExtensionConnected(false),
    );
    return () => {
      current = false;
    };
  }, [loads]);

  // Refresh while any ApplAI application is still in a working state; stop once none is.
  const working = groups !== null && GROUPS.some((group) => groups[group].some(isWorking));
  useEffect(() => {
    if (!working) return;
    const timer = setInterval(reload, POLL_MS);
    return () => clearInterval(timer);
  }, [working, reload]);

  const [contract, setContract] = useContractChoice();
  const shown = (group: Group) => groups?.[group].filter((row) => matches(contract, row)) ?? [];

  return (
    <div className="mx-auto max-w-215 space-y-7">
      {failed && <p role="alert" className="text-minus">{t("applications.error")}</p>}
      {groups && (
        <div className="flex justify-end">
          <ContractFilter items={GROUPS.flatMap((group) => groups[group])} choice={contract} onChoose={setContract} />
        </div>
      )}
      {groups &&
        GROUPS.map((group) => (
          <section key={group} aria-labelledby={`group-${group}`} className="space-y-3">
            <h2 id={`group-${group}`} className="text-xl font-semibold">
              {t(`applications.group.${group}`, { n: shown(group).length })}
            </h2>
            {shown(group).length === 0 ? (
              <p className="text-muted">{t("applications.none")}</p>
            ) : (
              <ul className="space-y-3">
                {shown(group).map((row) => (
                  <ApplicationRow
                    key={row.offer_id}
                    row={row}
                    extensionConnected={extensionConnected || demo}
                    onCorrect={onCorrect}
                    onValidate={onValidate}
                    onTrace={onTrace}
                    onStale={reload}
                    dropping={row.id !== null && row.id === dropping}
                    onDrop={() => setDropping(row.id)}
                    onDropEnd={(dropped) => {
                      setDropping(null);
                      if (dropped) reload();
                    }}
                  />
                ))}
              </ul>
            )}
          </section>
        ))}
    </div>
  );
}

function ApplicationRow({
  row,
  extensionConnected,
  onCorrect,
  onValidate,
  onTrace,
  onStale,
  dropping,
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
  onDrop: () => void;
  /** The panel closes: dropped is true once the application moved, the board loads again. */
  onDropEnd: (dropped: boolean) => void;
}) {
  const { t, lookup, formatTime } = useSettings();
  const old = row.origin === "old_workflow";
  // An application's state is translated; a Notion status stays as written.
  const state = old ? row.state : row.state && (lookup(`applications.state.${row.state}`) ?? row.state);
  const pill = "rounded-pill bg-raised px-3 py-1 text-sm";
  // A failure is shown instead of the spinner and of the gate: it is what the candidate must see.
  // Only the errors the row shows: a fill_error past answers_checked shows on final validation.
  const reviewError = row.state === "filled" ? row.review_error : null;
  // A form read page by page: a page not read, or not planned, before or after the answers gate.
  const pageError = row.state === "form_captured" || row.state === "answers_checked" ? row.form_url_error : null;
  const fillError = row.state === "answers_checked" || row.state === "form_captured" ? row.fill_error : null;
  // The form's URL the finder recorded, or the one the candidate pasted since.
  const [savedFormUrl, setSavedFormUrl] = useState<string | null>(null);
  const formUrl = savedFormUrl ?? row.form_url;
  // The error is the row's until the row shows the pasted URL: its own read may then fail, and say so.
  const formError = savedFormUrl !== null && savedFormUrl !== row.form_url ? null : row.form_url_error;
  const [pasted, setPasted] = useState("");
  // What the last paste failed on: the end of its message's key.
  const [failed, setFailed] = useState<"failed" | "past" | "unreachable" | "error" | null>(null);
  const id = row.id;
  // A form on a site outside the extension's list: keep its URL, report its host, and offer manual steps.
  const notAllowed = row.state === "created" && formError === "form_not_allowed";
  const host = notAllowed ? formHost(formUrl) : null;
  // A Workday sign-in page: the candidate signs in, in the tab the extension kept; the URL stays.
  const signIn = row.form_url_error === "form_sign_in_needed" && (row.state === "created" || pageError !== null);
  // A send that failed: the gate is the candidate's again, with the failure in its place.
  const sendError = row.state === "validated" ? row.send_error : null;
  // The agent that reads the form in Chrome failed: its code, until a retry or a pasted URL clears it.
  const agentError = row.state === "created" ? row.form_agent_error : null;
  // What that agent saw on the page, in its own sentence: then the row's only error.
  const agentReason = agentError !== null ? row.form_agent_reason : null;
  // The agent reading the form runs again on a form_not_allowed row: the spinner shows, not the old error.
  const reading = row.running === "form_reader";
  const hasError = agentError !== null || row.draft_error !== null || fillError !== null || reviewError !== null || pageError !== null || signIn || (notAllowed && !reading) || sendError !== null;
  // The form and « J’ai postulé » sit on the row, not behind « ⋯ », for a candidate who goes on by hand.
  const byHand = notAllowed || sendError !== null;
  // The stage the candidate can start again: the one whose error the row shows.
  const retry: RetryStage | null =
    agentError === "form_agent_sign_in" || agentError === "form_agent_captcha"
      ? "resume" // the candidate is through: the reader goes on in its tab
      : agentError !== null
      ? "capture"
      : row.state === "form_captured" && row.draft_error !== null
      ? "draft"
      : row.state === "answers_checked" && row.fill_error !== null
        ? "fill"
        : reviewError !== null
          ? "review"
          : null;
  // A stage's failure; a stage a stopped ApplAI cut short, or a filling stopped as its tab could not be
  // locked against sending, says so in a sentence of its own.
  const failure = (key: MessageKey, error: string) =>
    error.startsWith("interrupted_") || error === LOCK_FAILED
      ? serverMessage(error, lookup)
      : t(key, { error: serverMessage(error, lookup) });
  // The gate the candidate is at, for an application whose next move is theirs.
  const next = !old && row.state ? lookup(`applications.next.${row.state}`) : undefined;
  // A created card always offers it: a URL kept may be the offer's page, not its form. A sign-in page keeps its URL.
  const canPaste = id !== null && row.state === "created" && !signIn;
  const canDrop = id !== null && row.state !== "sent" && row.state !== "dropped";
  // A ref, not state: the panel's key listener may still hold the render from before the failure came back.
  const dropBusy = useRef(false);
  // The « ⋯ » menu: a click outside closes it, as a native <details> does not.
  const menu = useRef<HTMLDetailsElement>(null);
  const [upward, setUpward] = useState(false);
  function placeMenu() {
    const rect = menu.current?.getBoundingClientRect();
    if (!rect) return;
    setUpward(window.innerHeight - rect.bottom < MENU_MIN_SPACE);
  }
  useEffect(() => {
    const close = (event: MouseEvent) => {
      if (!menu.current?.contains(event.target as Node)) menu.current?.removeAttribute("open");
    };
    document.addEventListener("click", close);
    return () => document.removeEventListener("click", close);
  }, []);
  const [dropFailed, setDropFailed] = useState(false);
  const [retryBusy, setRetryBusy] = useState(false);
  const [retryFailed, setRetryFailed] = useState(false);
  // The detail of a 409 on « Reprendre »: why the API refused, shown instead of the generic failure.
  const [refusal, setRefusal] = useState<string | null>(null);
  // « J'ai postulé »: asked first, as a send cannot be taken back (ADR 0003).
  const [confirmSent, setConfirmSent] = useState(false);
  const [sentBusy, setSentBusy] = useState(false);
  const [sentFailed, setSentFailed] = useState(false);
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

  function markSentOutside(id: number) {
    if (sentBusy) return; // clicked again while the call is on its way
    setSentBusy(true);
    setSentFailed(false);
    api.markSentOutside(id).then(
      () => {
        setSentBusy(false);
        onStale(); // the board shows the row under Sent
      },
      (error: unknown) => {
        setSentBusy(false);
        // 409: the application moved on meanwhile; the board shows where it stands.
        if (error instanceof ApiError && error.status === 409) onStale();
        else setSentFailed(true);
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

  function drop(id: number, reasons: DropReason[], note: string) {
    if (dropBusy.current) return; // Enter pressed again while the drop is on its way
    dropBusy.current = true;
    setDropFailed(false);
    api.dropApplication(id, reasons, note || undefined).then(
      () => {
        dropBusy.current = false;
        onDropEnd(true);
      },
      (error: unknown) => {
        dropBusy.current = false;
        // 409: the application moved on meanwhile; the board shows where it stands.
        if (error instanceof ApiError && error.status === 409) onDropEnd(true);
        else setDropFailed(true);
      },
    );
  }

  function paste(event: FormEvent, id: number) {
    event.preventDefault();
    setFailed(null);
    api.pasteFormUrl(id, pasted.trim()).then(
      (saved) => setSavedFormUrl(saved.form_url),
      (error: unknown) => {
        const status = error instanceof ApiError ? error.status : null;
        if (status === 409) onStale(); // the row moved on: show where it stands
        setFailed(
          status === null
            ? "unreachable" // fetch rejected: no answer
            : status === 409
              ? "past"
              : status === 422
                ? "failed" // the scheme
                : "error",
        );
      },
    );
  }

  return (
    <li className="flex flex-wrap items-center gap-4 rounded-block bg-surface p-4">
      <Logo card={row} className="size-10 shrink-0 rounded-xl" />
      <div className="min-w-0 flex-1 basis-60">
        <h3 className="font-semibold [overflow-wrap:anywhere]">{row.title}</h3>
        <p className="text-sm text-muted [overflow-wrap:anywhere]">{row.company}</p>
      </div>
      {row.contract_type && <span className={pill}>{t(`contract.${row.contract_type}`)}</span>}
      {old && <span className={`${pill} text-muted`}>{t("applications.origin.old_workflow")}</span>}
      {state && <span className={pill}>{state}</span>}
      {row.fast_apply_at !== null && (
        <span className={`${pill} flex items-center gap-1.5 text-link`}>
          <FastApplyMark />
          {t("applications.fast_apply.mark")}
        </span>
      )}
      {!hasError && row.running && row.agent_state !== "running" && (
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
      {!hasError && !row.running && next &&<span className={`${pill} text-link`}>{next}</span>}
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
      {!old && row.state && row.state !== "sent" && <Steps state={row.state} />}
      {row.id !== null && row.state === "drafted" && (
        <button type="button" onClick={() => onCorrect(row)} className={button}>
          {t("correct.open")}
        </button>
      )}
      {row.id !== null && row.state === "sent" && (
        <button type="button" onClick={() => onValidate(row)} className={button}>
          {t("validation.open_sent")}
        </button>
      )}
      {row.id !== null && row.state !== null && CHECKABLE.includes(row.state) && (
        <button type="button" onClick={() => onValidate(row)} className={button}>
          {t("validation.open")}
        </button>
      )}
      {id !== null && canCancelFastApply && (
        <button type="button" disabled={cancelBusy} onClick={() => cancelFastApply(id)} className={button}>
          {t("applications.fast_apply.cancel")}
        </button>
      )}
      {/* The current step's action stays on the row; the others wait behind « ⋯ ». */}
      <details ref={menu} onToggle={() => menu.current?.open && placeMenu()} className="relative">
        <summary
          aria-label={t("applications.more")}
          onClick={() => !menu.current?.open && placeMenu()}
          className={`${button} list-none`}
        >
          <svg aria-hidden="true" viewBox="0 0 24 24" fill="currentColor" className="size-5">
            <circle cx="5" cy="12" r="2" />
            <circle cx="12" cy="12" r="2" />
            <circle cx="19" cy="12" r="2" />
          </svg>
        </summary>
        {/* An action chosen closes the menu. */}
        <div
          onClick={() => menu.current?.removeAttribute("open")}
          className={`absolute right-0 z-10 ${upward ? "bottom-full mb-2" : "mt-2"} flex w-max flex-col gap-2 rounded-block border border-outline bg-surface p-2 shadow-lg`}
        >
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
          {canDrop && !confirmSent && !byHand && (
            <button type="button" onClick={() => setConfirmSent(true)} className={button}>
              {t("applications.sent_outside.open")}
            </button>
          )}
          {canDrop && !dropping && (
            <button type="button" onClick={onDrop} className={button}>
              {t("validation.drop")}
            </button>
          )}
        </div>
      </details>
      {canDrop && dropping && (
        <div className="basis-full">
          <DeclinePanel
            kind="drop"
            reasons={DROP_REASONS}
            initial={row.offer_closed ? ["offer_closed"] : undefined}
            onCancel={() => {
              setDropFailed(false);
              onDropEnd(false);
            }}
            onSave={(reasons, note) => drop(id, reasons, note)}
          />
        </div>
      )}
      {canDrop && row.offer_closed && (
        <p role="note" className="basis-full rounded-block border border-unknown-border bg-unknown-bg px-3 py-2 text-sm text-unknown">
          {t("applications.offer_closed")}
        </p>
      )}
      {row.fast_apply_stopped && (
        <p role="note" className="basis-full rounded-block border border-unknown-border bg-unknown-bg px-3 py-2 text-sm text-unknown">
          {t("applications.fast_apply.stopped", {
            reason: lookup(`fast_apply.stopped.${row.fast_apply_stopped}`) ?? row.fast_apply_stopped,
          })}
        </p>
      )}
      {cancelFailed && (
        <p role="alert" className="basis-full text-sm text-minus">
          {t("decision.error")}
        </p>
      )}
      {dropFailed && (
        <p role="alert" className="basis-full text-sm text-minus">
          {t("applications.drop_failed")}
        </p>
      )}
      {byHand && (
        <div className="flex basis-full flex-wrap items-center gap-3">
          {agentReason === null && (
            <p role="alert" className="basis-full text-sm text-minus">
              {sendError !== null
                ? t("validation.send_error", { error: serverMessage(sendError, lookup) })
                : host
                  ? t("applications.form_not_allowed_host", { host })
                  : serverMessage("form_not_allowed", lookup)}
            </p>
          )}
          {formUrl && (
            <a href={formUrl} target="_blank" rel="noopener noreferrer" className={button}>
              {t("applications.form")}
            </a>
          )}
          {canDrop && !confirmSent && (
            <button type="button" onClick={() => setConfirmSent(true)} className={button}>
              {t("applications.sent_outside.open")}
            </button>
          )}
        </div>
      )}
      {canDrop && confirmSent && (
        <div className="flex basis-full flex-wrap items-center gap-3">
          <p className="basis-full">{t("applications.sent_outside.question")}</p>
          <button type="button" disabled={sentBusy} onClick={() => markSentOutside(id)} className={button}>
            {t("applications.sent_outside.confirm")}
          </button>
          <button
            type="button"
            onClick={() => {
              setConfirmSent(false);
              setSentFailed(false);
            }}
            className={button}
          >
            {t("decline.cancel")}
          </button>
        </div>
      )}
      {sentFailed && (
        <p role="alert" className="basis-full text-sm text-minus">
          {t("applications.sent_outside.failed")}
        </p>
      )}
      {row.draft_error && (
        <p role="alert" className="basis-full text-sm text-minus">
          {failure("applications.draft.error", row.draft_error)}
        </p>
      )}
      {agentError && (
        <p role="alert" className="basis-full text-sm text-minus">
          {agentReason ?? serverMessage(agentError, lookup)}
        </p>
      )}
      {(pageError || signIn) && (
        <p role="alert" className="basis-full text-sm text-minus">
          {signIn ? serverMessage("form_sign_in_needed", lookup) : t("applications.form_page.error")}
        </p>
      )}
      {(fillError || (row.state === "answers_checked" && !extensionConnected)) && (
        <p role="alert" className="basis-full text-sm text-minus">
          {fillError ? failure("applications.fill.error", fillError) : t("applications.fill.extension_disconnected")}
        </p>
      )}
      {reviewError && (
        <p role="alert" className="basis-full text-sm text-minus">
          {failure("applications.review.error", reviewError)}
        </p>
      )}
      {id !== null && retry && (
        <button type="button" disabled={retryBusy} onClick={() => retryStage(id, retry)} className={button}>
          {t(retry === "resume" ? "applications.resume" : "applications.retry")}
        </button>
      )}
      {(retryFailed || refusal !== null) && (
        <p role="alert" className="basis-full text-sm text-minus">
          {refusal ?? t("applications.retry_failed")}
        </p>
      )}
      {canPaste && (
        <form onSubmit={(event) => paste(event, id)} className="flex basis-full flex-wrap items-center gap-3">
          {formError && !notAllowed && agentReason === null && <p className="basis-full text-sm text-minus">{serverMessage(formError, lookup)}</p>}
          <input
            type="url"
            required
            aria-label={t("applications.form_url.label")}
            placeholder="https://"
            value={pasted}
            onChange={(event) => setPasted(event.target.value)}
            className="min-h-11 min-w-0 flex-1 basis-60 rounded-pill border border-outline bg-raised px-4"
          />
          <button type="submit" className={button}>
            {t("applications.form_url.save")}
          </button>
        </form>
      )}
      {failed && (
        <p role="alert" className="basis-full text-sm text-minus">
          {t(`applications.form_url.${failed}`)}
        </p>
      )}
    </li>
  );
}
