import { useCallback, useEffect, useRef, useState } from "react";
import { GROUPS, api, type Applications, type Group, type Row } from "../api";
import ContractFilter, { matches, useContractChoice } from "../shared/ContractFilter";
import ApplicationRow from "./ApplicationRow";
import CorrectScreen from "../correct/CorrectScreen";
import { useDemo } from "../shared/lib/demo";
import FinalValidationScreen from "../final-validation/FinalValidationScreen";
import SendStrip from "./SendStrip";
import SentPanel from "../sent/SentPanel";
import { useSettings } from "../shared/lib/settings";
import TraceScreen from "../trace/TraceScreen";

const POLL_MS = 4000;
const WORKING_STATES = new Set(["created", "form_captured", "drafted", "answers_checked", "filled", "validated"]);

function isWorking(row: Row): boolean {
  return row.id !== null && (row.running !== null || (row.state !== null && WORKING_STATES.has(row.state)));
}

/** The last board read, null before the first; onLoaded takes the one read next. */
type Loaded = { groups: Applications | null; onLoaded: (groups: Applications) => void };

/** The Applications dashboard, or the Correct screen of the application being corrected. */
export default function ApplicationsScreen(loaded: Loaded) {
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
  return <Board {...loaded} onCorrect={setCorrecting} onValidate={setValidating} onTrace={setTracing} />;
}

/** The sent application whose panel is open; opened is counted, so opening it again loads it again. */
type Viewing = { row: Row; opened: number };

// waiting is shown in in_progress, marked your turn: one group for every unsent step.
const SHOWN = ["in_progress", "interviews", "exchanges", "sent", "refused", "dropped", "archived"] as const;
const FOLDED: Group[] = ["dropped", "archived"]; // the owner opens them when needed

/** Every application in seven groups, the latest change first. */
function Board({
  groups,
  onLoaded,
  onCorrect,
  onValidate,
  onTrace,
}: Loaded & {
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
        onLoaded(loaded);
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
  }, [loads, onLoaded]);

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
      {!groups && !failed && <p role="status" className="text-muted">{t("screen.loading")}</p>}
      {groups && (
        <div className="flex justify-end">
          <ContractFilter items={GROUPS.flatMap((group) => groups[group])} choice={contract} onChoose={setContract} />
        </div>
      )}
      {groups && <SendStrip groups={groups} contract={contract} />}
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
