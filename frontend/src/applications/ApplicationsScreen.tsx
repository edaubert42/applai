import { useCallback, useEffect, useRef, useState } from "react";
import { GROUPS, api, type Applications, type Group, type Row } from "../api";
import ContractFilter, { matches, useContractChoice } from "../shared/ContractFilter";
import ApplicationRow from "./ApplicationRow";
import LineRow from "./LineRow";
import CorrectScreen from "../correct/CorrectScreen";
import { useDemo } from "../shared/lib/demo";
import FinalValidationScreen from "../final-validation/FinalValidationScreen";
import SendStrip from "./SendStrip";
import SentPanel from "../sent/SentPanel";
import { byProcess } from "../shared/lib/rounds";
import { useSettings, useStored } from "../shared/lib/settings";
import TraceScreen from "../trace/TraceScreen";

const POLL_MS = 4000;
const WORKING_STATES = new Set(["created", "form_captured", "drafted", "answers_checked", "filled", "validated"]);

function isWorking(row: Row): boolean {
  const preparing = row.rounds.some((round) => round.preparing); // a prep sheet, its run started or not
  return row.id !== null && (row.running !== null || preparing || (row.state !== null && WORKING_STATES.has(row.state)));
}

/** The last board read, null before the first; onLoaded takes the one read next. */
type Loaded = { groups: Applications | null; onLoaded: (groups: Applications) => void };

/** An application asked for from elsewhere: the board shows its row, then says so with onFound. */
type Sought = { sought: { id: number } | null; onFound: () => void };

/** The Applications dashboard, or the Correct screen of the application being corrected. */
export default function ApplicationsScreen(loaded: Loaded & Sought) {
  const [correcting, setCorrecting] = useState<Row | null>(null);
  const [validating, setValidating] = useState<Row | null>(null);
  const [tracing, setTracing] = useState<Row | null>(null);
  const [asked, setAsked] = useState(loaded.sought);
  if (asked !== loaded.sought) { // the board shows, whatever screen was open
    setAsked(loaded.sought);
    if (loaded.sought) {
      setCorrecting(null);
      setValidating(null);
      setTracing(null);
    }
  }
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
  return <Board {...loaded} onCorrect={setCorrecting} onValidate={setValidating} onTrace={setTracing} />;
}

/** The sent application whose panel is open; opened is counted, so opening it again loads it again. debrief: the
 * round whose debrief is open there, by its id. */
type Viewing = { row: Row; opened: number; debrief: number | null };

// The groups each toggle shows. waiting is shown in in_progress: one group for every unsent step.
const TOGGLES = {
  to_finalize: ["in_progress"],
  sent: ["sent"],
  in_process: ["interviews", "exchanges"],
  ended: ["refused", "dropped", "archived"],
} as const satisfies Record<string, readonly Group[]>;
type Toggle = keyof typeof TOGGLES;
const NAMES = Object.keys(TOGGLES) as Toggle[];
const HEADED = [...TOGGLES.in_process, ...TOGGLES.ended]; // a toggle of several statuses names each
const toggleOf = (group: Group) => NAMES.find((name) => (TOGGLES[name] as readonly Group[]).includes(group)) ?? "to_finalize"; // waiting too

/** The applications of the chosen toggle, the latest change first in each status. */
function Board({
  groups,
  onLoaded,
  onCorrect,
  onValidate,
  onTrace,
  sought,
  onFound,
}: Loaded & Sought & {
  onCorrect: (row: Row) => void;
  onValidate: (row: Row) => void;
  onTrace: (row: Row) => void;
}) {
  const { t } = useSettings();
  const [failed, setFailed] = useState(false);
  const [extensionConnected, setExtensionConnected] = useState(true);
  const demo = useDemo(); // the demo replays its fills: no extension needed
  const [loads, setLoads] = useState(0); // a row found stale asks for the board again
  const reload = useCallback(() => setLoads((count) => count + 1), []);
  // The application whose drop panel is open: one at a time, as the panel listens to the keys.
  const [dropping, setDropping] = useState<number | null>(null);
  const [viewing, setViewing] = useState<Viewing | null>(null);
  // The application whose archive panel is open, on its row or in the side panel: one at a time, as for a drop.
  const [archiving, setArchiving] = useState<{ id: number; at: "row" | "panel" } | null>(null);
  const endArchive = useCallback((moved: boolean) => {
    setArchiving(null);
    if (moved) reload();
  }, [reload]);
  // The question goes once its application moved on (refused meanwhile), or its side panel closed.
  const asked = archiving && groups && GROUPS.flatMap((group) => groups[group]).find((row) => row.id === archiving.id);
  if (archiving && (asked?.state !== "sent" || asked.archived_at !== null || (archiving.at === "panel" && viewing?.row.id !== archiving.id))) {
    setArchiving(null);
  }
  const opener = useRef<HTMLElement | null>(null); // the button to give the focus back to
  const view = useCallback((row: Row, from: HTMLElement) => {
    opener.current = from;
    setViewing((old) => ({ row, opened: (old?.opened ?? 0) + 1, debrief: null }));
  }, []);
  const setDebrief = useCallback((debrief: number | null) => setViewing((old) => old && { ...old, debrief }), []);
  // The panel already open on the application stays, with what is typed in it.
  const openDebrief = useCallback((row: Row, debrief: number, from: HTMLElement | null) => {
    opener.current = from;
    setViewing((old) => (old?.row.id === row.id ? { ...old, debrief } : { row, opened: (old?.opened ?? 0) + 1, debrief }));
  }, []);
  const closeView = useCallback(() => {
    setViewing(null);
    opener.current?.focus();
  }, []);

  const [contract, setContract] = useContractChoice();
  const [toggle, setToggle] = useStored<Toggle>("applai.toggle", NAMES, "to_finalize");
  const [inView, setInView] = useState<{ id: number } | null>(null); // the row to scroll to, once shown

  useEffect(() => {
    let current = true;
    api.applications().then(
      (loaded) => {
        if (!current) return;
        onLoaded(loaded);
        setFailed(false);
        // Chosen on this answer, not on the board kept: the reply may just have moved the row.
        if (sought) {
          const group = GROUPS.find((name) => loaded[name].some((r) => r.id === sought.id));
          const row = group && loaded[group].find((r) => r.id === sought.id);
          if (group && row) {
            setToggle(toggleOf(group));
            setContract((choice) => (matches(choice, row) ? choice : "all"));
            setViewing(null);
            setInView(sought);
          }
          onFound();
        }
        // The open panel follows its row: a refusal, or its undo, shows there too.
        setViewing((old) => {
          const row = old && GROUPS.flatMap((group) => loaded[group]).find((r) => r.id === old.row.id);
          return old && row ? { ...old, row } : old;
        });
      },
      () => {
        if (!current) return;
        setFailed(true);
        if (sought) onFound(); // dropped: a later reload must not move the candidate
      },
    );
    api.browserStatus().then(
      (status) => current && setExtensionConnected(status.connected),
      () => current && setExtensionConnected(false),
    );
    return () => {
      current = false;
    };
  }, [loads, onLoaded, sought, onFound, setToggle, setContract]);
  useEffect(() => {
    if (inView) document.getElementById(`application-${inView.id}`)?.scrollIntoView?.({ block: "center" });
  }, [inView]);

  // Refresh while any applAI application is still in a working state; stop once none is.
  const working = groups !== null && GROUPS.some((group) => groups[group].some(isWorking));
  useEffect(() => {
    if (!working) return;
    const timer = setInterval(reload, POLL_MS);
    return () => clearInterval(timer);
  }, [working, reload]);

  // changed_at is a fixed-format UTC string: it sorts as text; the sort is stable, so your turn wins a tie.
  const rows = (group: Group) => {
    if (!groups) return [];
    if (group === "interviews") return [...groups.interviews].sort(byProcess);
    return group === "in_progress" ? [...groups.waiting, ...groups.in_progress].sort((a, b) => b.changed_at.localeCompare(a.changed_at)) : groups[group];
  };
  const shown = (group: Group) => rows(group).filter((row) => matches(contract, row));
  const choose = (name: Toggle) => {
    if (name === toggle) return;
    setToggle(name);
    setViewing(null); // the panel belongs to a row that leaves the screen
  };

  return (
    <div className={`mx-auto flex flex-col gap-6 lg:flex-row lg:items-start ${viewing ? "max-w-350" : "max-w-215"}`}>
    <div className="min-w-0 flex-1 space-y-7">
      {failed && <p role="alert" className="text-minus">{t("applications.error")}</p>}
      {!groups && !failed && <p role="status" className="text-muted">{t("screen.loading")}</p>}
      {groups && (
        <div className="flex justify-end">
          <ContractFilter items={GROUPS.flatMap((group) => groups[group])} choice={contract} onChoose={setContract} />
        </div>
      )}
      {groups && <SendStrip groups={groups} contract={contract} />}
      {groups && (
        <div className="space-y-3">
          <div role="group" aria-label={t("applications.toggle.label")} className="@container">
            <div className="grid grid-cols-2 gap-1 rounded-block bg-raised p-1 @xl:grid-cols-4 @xl:rounded-pill">
              {NAMES.map((name) => (
                <button
                  key={name}
                  type="button"
                  aria-pressed={name === toggle}
                  onClick={() => choose(name)}
                  className={`flex min-h-11 cursor-pointer flex-wrap items-center justify-center gap-x-2 rounded-pill px-2 font-medium focus-visible:outline-2 focus-visible:outline-link ${
                    name === toggle ? "blue-pill" : "text-muted hover:text-text"
                  }`}
                >
                  {t(`applications.toggle.${name}`)}{" "}
                  <span className={`rounded-pill px-2 text-sm ${name === toggle ? "bg-on-primary text-primary" : "bg-surface"}`}>
                    {TOGGLES[name].reduce((n, group) => n + shown(group).length, 0)}
                  </span>
                </button>
              ))}
            </div>
          </div>
          {/* Every toggle stays mounted: an action still on its way keeps its row, to say it failed. */}
          {NAMES.map((name) => {
          const lists = TOGGLES[name].map((group) => [group, shown(group)] as const).filter(([, list]) => list.length > 0);
          return (
          <section key={name} hidden={name !== toggle} aria-label={t(`applications.toggle.${name}`)} className="space-y-3">
          {name === toggle && lists.length === 0 && <p className="text-muted">{t("applications.none")}</p>}
          {lists.map(([group, list]) => {
            const heading = HEADED.find((name) => name === group);
            return (
              <section key={group} aria-labelledby={heading && `group-${heading}`} className="space-y-3">
                {heading && (
                  <h2 id={`group-${heading}`} className="px-1 text-sm font-semibold text-muted">
                    {t(`applications.group.${heading}`, { n: list.length })}
                  </h2>
                )}
                <ul className="space-y-2">
                  {list.map((row) => name !== "to_finalize" ? (
                    <LineRow
                      key={row.offer_id}
                      row={row}
                      group={group}
                      onView={view}
                      onDebrief={openDebrief}
                      selected={row.id !== null && row.id === viewing?.row.id}
                      onTrace={onTrace}
                      onStale={reload}
                      archiving={archiving?.at === "row" && archiving.id === row.id}
                      onArchive={() => row.id !== null && setArchiving({ id: row.id, at: "row" })}
                      onArchiveEnd={endArchive}
                    />
                  ) : (
                    <ApplicationRow
                      key={row.offer_id}
                      row={row}
                      extensionConnected={extensionConnected || demo}
                      onCorrect={onCorrect}
                      onValidate={onValidate}
                      onTrace={onTrace}
                      onStale={reload}
                      dropping={row.id !== null && row.id === dropping}
                      away={name !== toggle}
                      onDrop={() => setDropping(row.id)}
                      onDropEnd={(dropped) => {
                        setDropping(null);
                        if (dropped) reload();
                      }}
                    />
                  ))}
                </ul>
              </section>
            );
          })}
          </section>
          );
          })}
        </div>
      )}
    </div>
    {viewing && (
      <SentPanel
        key={`${viewing.row.id}-${viewing.opened}`} row={viewing.row} debrief={viewing.debrief} onDebrief={setDebrief} onClose={closeView} onChanged={reload}
        archiving={archiving?.at === "panel" && archiving.id === viewing.row.id}
        onArchive={() => viewing.row.id !== null && setArchiving({ id: viewing.row.id, at: "panel" })}
        onArchiveEnd={endArchive}
      />
    )}
    </div>
  );
}
