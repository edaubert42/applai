import { useCallback, useEffect, useLayoutEffect, useRef, useState, type FormEvent } from "react";
import { ApiError, DROP_REASONS, GROUPS, api, type Applications, type Cause, type DropReason, type Group, type RetryStage, type Row } from "../api";
import ContractFilter, { matches, useContractChoice } from "../shared/ContractFilter";
import CorrectScreen from "../correct/CorrectScreen";
import DeclinePanel from "../shared/DeclinePanel";
import { useDemo } from "../shared/lib/demo";
import FastApplyMark from "../shared/FastApplyMark";
import FinalValidationScreen from "../final-validation/FinalValidationScreen";
import Mark from "../shared/Mark";
import { reloadExtension } from "../shared/ReloadExtension";
import { Logo, RowCompany } from "../shared/ReviewCard";
import RefusalButton from "../shared/RefusalButton";
import RefusalNote from "./RefusalNote";
import SentPanel from "../sent/SentPanel";
import { useSettings } from "../shared/lib/settings";
import { button } from "../shared/lib/styles";
import TraceScreen from "../trace/TraceScreen";

const CHECKABLE = ["reviewed", "form_checked", "validated"];
const POLL_MS = 4000;
const WORKING_STATES = new Set(["created", "form_captured", "drafted", "answers_checked", "filled", "validated"]);
const MENU_MIN_SPACE = 260;

function isWorking(row: Row): boolean {
  return row.id !== null && (row.running !== null || (row.state !== null && WORKING_STATES.has(row.state)));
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

/** The Applications dashboard, or the Correct screen of the application being corrected. */
export default function ApplicationsScreen() {
  const [correcting, setCorrecting] = useState<Row | null>(null);
  const [validating, setValidating] = useState<Row | null>(null);
  const [tracing, setTracing] = useState<Row | null>(null);
  // The board loads again each time it comes back, so a closed gate shows in the state.
  if (correcting) {
    const back = () => setCorrecting(null);
    return <CorrectScreen row={correcting} onBack={back} onDone={back} />;
  }
  if (validating) {
    const back = () => setValidating(null);
    // The reopened application is drafted now: the Correct screen opens on it.
    const reopen = () => {
      setValidating(null);
      setCorrecting({ ...validating, state: "drafted" });
    };
    return <FinalValidationScreen row={validating} onBack={back} onDone={back} onReopen={reopen} />;
  }
  if (tracing) return <TraceScreen row={tracing} onBack={() => setTracing(null)} />;
  return <Board onCorrect={setCorrecting} onValidate={setValidating} onTrace={setTracing} />;
}

/** The sent application whose panel is open; opened is counted, so opening it again loads it again. */
type Viewing = { row: Row; opened: number };

// waiting is shown in in_progress, marked your turn: one group for every unsent step.
const SHOWN = ["in_progress", "sent", "refused", "dropped", "archived"] as const;
const FOLDED: Group[] = ["dropped", "archived"]; // the owner opens them when needed

/** Every application in five groups, the latest change first. */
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
  const [viewing, setViewing] = useState<Viewing | null>(null);
  const opener = useRef<HTMLElement | null>(null); // the button to give the focus back to
  const view = useCallback((row: Row, from: HTMLElement) => {
    opener.current = from;
    setViewing((old) => ({ row, opened: (old?.opened ?? 0) + 1 }));
  }, []);
  const closeView = useCallback(() => {
    setViewing(null);
    opener.current?.focus();
  }, []);

  useEffect(() => {
    let current = true;
    api.applications().then(
      (loaded) => {
        if (!current) return;
        setGroups(loaded);
        setFailed(false);
        // The open panel follows its row: a refusal, or its undo, shows there too.
        setViewing((old) => {
          const row = old && GROUPS.flatMap((group) => loaded[group]).find((r) => r.id === old.row.id);
          return old && row ? { ...old, row } : old;
        });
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

  // Refresh while any applAI application is still in a working state; stop once none is.
  const working = groups !== null && GROUPS.some((group) => groups[group].some(isWorking));
  useEffect(() => {
    if (!working) return;
    const timer = setInterval(reload, POLL_MS);
    return () => clearInterval(timer);
  }, [working, reload]);

  const [contract, setContract] = useContractChoice();
  // changed_at is a fixed-format UTC string: it sorts as text; the sort is stable, so your turn wins a tie.
  const rows = (group: Group) =>
    !groups ? [] : group === "in_progress" ? [...groups.waiting, ...groups.in_progress].sort((a, b) => b.changed_at.localeCompare(a.changed_at)) : groups[group];
  const shown = (group: Group) => rows(group).filter((row) => matches(contract, row));

  return (
    <div className={`mx-auto flex items-start gap-6 ${viewing ? "max-w-350" : "max-w-215"}`}>
    <div className="min-w-0 flex-1 space-y-7">
      {failed && <p role="alert" className="text-minus">{t("applications.error")}</p>}
      {groups && (
        <div className="flex justify-end">
          <ContractFilter items={GROUPS.flatMap((group) => groups[group])} choice={contract} onChoose={setContract} />
        </div>
      )}
      {groups &&
        SHOWN.map((group) => (
          <section key={group} aria-labelledby={`group-${group}`}>
            <details open={!FOLDED.includes(group)} className="space-y-3">
              <summary className="cursor-pointer">
                <h2 id={`group-${group}`} className="inline text-xl font-semibold">
                  {t(`applications.group.${group}`, { n: shown(group).length })}
                </h2>
              </summary>
              {shown(group).length === 0 ? (
                <p className="text-muted">{t("applications.none")}</p>
              ) : (
                <ul className="space-y-3">
                  {shown(group).map((row) => (
                    <ApplicationRow
                      key={row.offer_id}
                      row={row}
                      yourTurn={groups.waiting.includes(row)}
                      extensionConnected={extensionConnected || demo}
                      onCorrect={onCorrect}
                      onValidate={onValidate}
                      onView={view}
                      selected={row.id !== null && row.id === viewing?.row.id}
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
            </details>
          </section>
        ))}
    </div>
    {viewing && <SentPanel key={`${viewing.row.id}-${viewing.opened}`} row={viewing.row} onClose={closeView} onChanged={reload} />}
    </div>
  );
}

function ApplicationRow({
  row,
  yourTurn,
  extensionConnected,
  onCorrect,
  onValidate,
  onView,
  selected,
  onTrace,
  onStale,
  dropping,
  onDrop,
  onDropEnd,
}: {
  row: Row;
  yourTurn: boolean;
  extensionConnected: boolean;
  onCorrect: (row: Row) => void;
  onValidate: (row: Row) => void;
  onView: (row: Row, from: HTMLElement) => void;
  selected: boolean;
  onTrace: (row: Row) => void;
  onStale: () => void;
  dropping: boolean;
  onDrop: () => void;
  /** The panel closes: dropped is true once the application moved, the board loads again. */
  onDropEnd: (dropped: boolean) => void;
}) {
  const { t, lookup, formatTime, language } = useSettings();
  const notionOnly = row.id === null;
  // An application's state is translated; a Notion status stays as written.
  const state = notionOnly ? row.state : row.state && (lookup(`applications.state.${row.state}`) ?? row.state);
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
  const [pasted, setPasted] = useState("");
  // What the last paste failed on: the end of its message's key.
  const [failed, setFailed] = useState<"failed" | "past" | "unreachable" | "error" | null>(null);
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
  const canDrop = id !== null && !sent && row.state !== "dropped";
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
  // A layout effect: the listener is there as soon as the row is, not after a deferred paint.
  useLayoutEffect(() => {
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
  // « Repêcher »: asked first; the application goes back to its stage before the drop.
  const canRescue = id !== null && row.state === "dropped";
  const [confirmRescue, setConfirmRescue] = useState(false);
  const [rescueBusy, setRescueBusy] = useState(false);
  const [rescueFailed, setRescueFailed] = useState(false);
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

  function rescue(id: number) {
    if (rescueBusy) return; // clicked again while the call is on its way
    setRescueBusy(true);
    setRescueFailed(false);
    api.rescueApplication(id).then(
      () => {
        setRescueBusy(false);
        onStale(); // the board shows the row in progress
      },
      (error: unknown) => {
        setRescueBusy(false);
        // 409: it is no longer dropped; the board shows where it stands.
        if (error instanceof ApiError && error.status === 409) onStale();
        else setRescueFailed(true);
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
      {state && <span className={pill}>{state}</span>}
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
          {t("applications.acknowledged", {
            day: new Date(row.acknowledged_at).toLocaleDateString(language, { day: "numeric", month: "short" }),
          })}
        </p>
      )}
      <RefusalNote row={row} onDone={onStale} />
      {causeLine && (
        <p role={cause === "cap" ? "status" : "alert"} className={`basis-full text-sm ${cause === "cap" ? "text-muted" : "text-minus"}`}>
          {causeLine}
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
            <button type="button" onClick={(event) => onView(row, event.currentTarget)} className={button}>
              {t("validation.open_sent")}
            </button>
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
        <details ref={menu} onToggle={() => menu.current?.open && placeMenu()} className="relative ml-auto">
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
          {/* An action chosen closes the menu. z-20: above the stepper dots (z-10) of the card below. */}
          <div
            onClick={() => menu.current?.removeAttribute("open")}
            className={`absolute right-0 z-20 ${upward ? "bottom-full mb-2" : "mt-2"} flex w-max flex-col gap-2 rounded-block border border-outline bg-surface p-2 shadow-lg`}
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
            {canDrop && !dropping && cause !== "closed" && (
              <button type="button" onClick={onDrop} className={button}>
                {t("validation.drop")}
              </button>
            )}
          </div>
        </details>
      </div>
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
      {canRescue && confirmRescue && (
        <div className="flex basis-full flex-wrap items-center gap-3">
          <p className="basis-full">{t("applications.rescue.question")}</p>
          <button type="button" disabled={rescueBusy} onClick={() => rescue(id)} className={button}>
            {t("applications.rescue.confirm")}
          </button>
          <button
            type="button"
            onClick={() => {
              setConfirmRescue(false);
              setRescueFailed(false);
            }}
            className={button}
          >
            {t("decline.cancel")}
          </button>
        </div>
      )}
      {rescueFailed && (
        <p role="alert" className="basis-full text-sm text-minus">
          {t("applications.rescue.failed")}
        </p>
      )}
      {(retryFailed || refusal !== null) && (
        <p role="alert" className="basis-full text-sm text-minus">
          {refusal ?? t("applications.retry_failed")}
        </p>
      )}
      {canPaste && (
        <form onSubmit={(event) => paste(event, id)} className="flex basis-full flex-wrap items-center gap-3">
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
