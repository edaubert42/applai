import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { ApiError, ROUND_KINDS, api, type Debrief as Stored, type DebriefValues, type Round, type Row } from "../api";
import { toLocal, toUtc, useRoundTime } from "../shared/lib/rounds";
import { useSettings, type MessageKey } from "../shared/lib/settings";
import { button } from "../shared/lib/styles";
import { Block } from "./TrainingAttempt";

const STEPS = ["round", "waiting", "refusal"] as const;
type Step = (typeof STEPS)[number];
const MAX_QUESTIONS = 50;
const field = "min-h-11 w-full min-w-0 rounded-block border border-outline bg-background px-4 py-2";
const pill = "min-h-11 cursor-pointer rounded-pill px-4 font-medium focus-visible:outline-2 focus-visible:outline-link disabled:opacity-50";

/** What is typed of a debrief and not saved yet. */
export interface Draft {
  round: Round; // as it was when typing began: still there once deleted elsewhere
  version: number; // the one stored that saving replaces
  saved: string | null; // what the last save sent: a refusal tried again does not send it twice
  questions: { key: number; text: string; hard: boolean }[]; // key: its own, whatever is typed
  went_well: string;
  was_hard: string;
  step: Step | null;
  // Of another round, only what the candidate chose: the rest follows the round it fills.
  pick?: number | "new";
  kind?: Round["kind"];
  starts_at?: string;
  answer_on: string;
}

type Problem = Extract<MessageKey, `debrief.problem.${string}`>;
const CODES: Record<string, Problem> = {
  debrief_changed: "debrief.problem.changed", debrief_pick: "debrief.problem.pick", debrief_refused: "debrief.problem.refused",
  debrief_archived: "debrief.problem.archived",
};
function problemOf(error: unknown): Problem {
  if (!(error instanceof ApiError)) return "debrief.problem.unreachable";
  if (error.status === 422) return "debrief.problem.invalid";
  return CODES[String(error.detail)] ?? "debrief.problem.failed"; // a 404: the board says the round is gone
}

/** The stored debrief as a draft, or an empty one. A next round already held, or deleted, is no longer to come. */
function draftOf(round: Round, planned: Round[]): Draft {
  const { debrief } = round;
  const next = debrief?.next ?? null;
  return {
    round, version: debrief?.version ?? 0, saved: null,
    questions: (debrief?.questions ?? []).map((question, key) => ({ key, ...question })),
    went_well: debrief?.went_well ?? "", was_hard: debrief?.was_hard ?? "",
    step: next?.step === "round" && !planned.some((one) => one.id === debrief?.next_round) ? null : (next?.step ?? null),
    answer_on: (next?.step === "waiting" && next.answer_on) || "",
  };
}

/** The debrief of a round, in place of the list: every part optional. typed: what is not saved yet, held by
 * the caller so that closing it loses nothing. A refusal chosen is recorded by its own route once the debrief is
 * saved. onClose: back to the list; onChanged: the board loads again, and row with it. */
export default function Debrief({ row, round, typed, setTyped, onClose, onChanged }: {
  row: Row; round: Round; typed: Draft | undefined; setTyped: (draft: Draft | undefined) => void;
  onClose: () => void; onChanged: () => void;
}) {
  const { t, formatDate } = useSettings();
  const time = useRoundTime();
  const id = row.id as number;
  const open = row.state === "sent" && row.archived_at === null; // else no next step to note, nor a refusal
  const refused = row.state === "refused";
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  const first = useRef<HTMLInputElement>(null);
  useEffect(() => first.current?.focus(), []);

  const at = row.rounds.findIndex((one) => one.id === round.id);
  const planned = row.rounds.filter((one) => one.status === "planned" && one.id !== round.id);
  const draft = typed ?? draftOf(round, planned);
  const type = (changes: Partial<Draft>) => setTyped({ ...draft, ...changes });

  // The planned round the next step fills: the one chosen, else the one this debrief gave before, else the only
  // one when it comes after. null: none is planned, one is added. undefined: the candidate has to choose.
  const mine = planned.find((one) => one.id === round.debrief?.next_round);
  const only = planned.length === 1 && row.rounds.indexOf(planned[0] as Round) > at ? planned[0] : undefined;
  const pick =
    planned.length === 0 ? null
      : draft.pick === "new" ? "new"
        : draft.pick !== undefined ? planned.find((one) => one.id === draft.pick)?.id
          : (mine ?? only)?.id;
  const filled = planned.find((one) => one.id === pick);
  const kind = draft.kind ?? filled?.kind ?? "other";
  const startsAt = draft.starts_at ?? toLocal(filled?.starts_at ?? null);

  const questions = draft.questions.map(({ text, hard }) => ({ text: text.trim(), hard })).filter(({ text }) => text);
  const values: Omit<DebriefValues, "version"> = {
    questions, went_well: draft.went_well.trim(), was_hard: draft.was_hard.trim(),
    next:
      !open || draft.step === null || draft.step === "refusal" ? null
        : draft.step === "waiting" ? { step: "waiting", answer_on: draft.answer_on || null }
          : {
              step: "round", pick: pick ?? null,
              ...(kind !== filled?.kind && { kind }),
              ...(startsAt !== toLocal(filled?.starts_at ?? null) && { starts_at: toUtc(startsAt) }),
            },
  };
  const stored = round.debrief;
  // What saving changes: the questions already hard have joined, and a round not held is told to no sheet.
  const hard = questions.filter((question) => question.hard && !stored?.questions.some((one) => one.hard && one.text === question.text));
  const told = open && draft.step !== "refusal" && round.status === "done";
  // Saved since this one was read: with the same words and next step, by its own save, whose answer was lost, and
  // nothing is lost by saving over it; else elsewhere.
  const said = ({ questions, went_well, was_hard, next }: Omit<Stored, "version" | "next_round">) =>
    JSON.stringify([questions.map((one) => [one.text, one.hard]), went_well, was_hard, open && [next?.step, next?.step === "waiting" && next.answer_on]]);
  const newer = typed && stored && stored.version > typed.version ? stored : null;
  const other = newer && said(newer) !== said(values) ? newer : null;
  const version = newer && !other ? newer.version : draft.version;
  const shown = problem === "debrief.problem.changed" && newer && !other ? null : problem;
  const gone = at < 0;
  const mustPick = open && draft.step === "round" && pick === undefined;
  const refusalFailed = problem === "debrief.problem.refusal" || problem === "debrief.problem.refusal_unreachable";

  async function save() {
    if (busy) return; // clicked again while the call is on its way
    setBusy(true);
    setProblem(null);
    // A refusal asked to be tried again stays so once archived: an archived application can still be refused.
    const refusing = draft.step === "refusal" && (open || (refusalFailed && !refused));
    const sent = JSON.stringify(values);
    let failure: Problem | null = null;
    try {
      if (!refusing || draft.saved !== sent) {
        const saved = await api.saveDebrief(id, round.id, { version, ...values });
        if (refusing) setTyped({ ...draft, version: saved.version, saved: sent });
      }
      if (refusing) {
        failure = await api.refuse(id).then(
          () => null,
          (error: unknown) => {
            if (!(error instanceof ApiError)) return "debrief.problem.refusal_unreachable";
            return error.status === 409 ? null : "debrief.problem.refusal"; // 409: refused already, by a mail or in another tab
          },
        );
      }
    } catch (error) {
      failure = problemOf(error);
    }
    setBusy(false);
    setProblem(failure);
    onChanged();
    if (failure) return;
    setTyped(undefined);
    onClose();
  }

  const lastKey = Math.max(-1, ...draft.questions.map((question) => question.key));
  const lines = draft.questions.length < MAX_QUESTIONS ? [...draft.questions, { key: lastKey + 1, text: "", hard: false }] : draft.questions;
  const ask = (key: number, changes: Partial<Draft["questions"][number]>) =>
    type({ questions: lines.map((line) => (line.key === key ? { ...line, ...changes } : line)).filter((line) => line.key <= lastKey || line.text) });
  const nextLine = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.key === "Enter") event.currentTarget.closest("li")?.nextElementSibling?.querySelector("input")?.focus();
  };
  const named = (one: Round) =>
    [t("rounds.position", { n: one.position ?? 0, count: row.round_count }), t(`rounds.kind.${one.kind}`), time(one) ?? t("rounds.process.to_schedule")].join(" · ");
  const text = (name: "went_well" | "was_hard") => (
    <Block title={t(`debrief.${name}`)}>
      <textarea aria-label={t(`debrief.${name}`)} rows={3} maxLength={5000} value={draft[name]} onChange={(event) => type({ [name]: event.target.value })} className={field} />
    </Block>
  );

  return (
    <div
      className="@container space-y-4"
      onKeyDown={(event) => {
        if (event.key !== "Escape") return;
        event.stopPropagation(); // never closes the panel, with a debrief typed in it
        if (!typed && !busy) onClose();
      }}
    >
      <div>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-xl font-semibold">{t("debrief.title")}</h3>
          {round.position !== null && <span className="rounded-pill bg-raised px-3 py-1 text-sm font-semibold text-link">{t("rounds.position", { n: round.position, count: row.round_count })}</span>}
        </div>
        <p className="text-sm text-muted">{[t(`rounds.kind.${round.kind}`), time(round), t("debrief.hint")].filter(Boolean).join(" · ")}</p>
      </div>
      <fieldset disabled={busy} className="min-w-0 space-y-3">
        <Block title={t("debrief.questions")}>
          <ul className="space-y-2">
            {lines.map((line, n) => (
              <li key={line.key} className="flex flex-wrap items-center gap-2">
                <input
                  ref={n === 0 ? first : undefined} aria-label={t("training.go_to", { n: n + 1 })} placeholder={t("debrief.question.hint")} maxLength={500}
                  value={line.text} onChange={(event) => ask(line.key, { text: event.target.value })} onKeyDown={nextLine} className={`${field} flex-1 basis-60`}
                />
                {line.text.trim() && (
                  <button
                    type="button" aria-label={`${t("training.mark.to_work_on")} · ${t("training.go_to", { n: n + 1 })}`} aria-pressed={line.hard}
                    onClick={() => ask(line.key, { hard: !line.hard })}
                    className={`${pill} shrink-0 border ${line.hard ? "border-unknown-border bg-unknown-bg text-unknown" : "border-raised bg-raised"}`}
                  >
                    <span aria-hidden="true">{line.hard ? "✓ " : null}</span>
                    {t("training.mark.to_work_on")}
                  </button>
                )}
              </li>
            ))}
          </ul>
        </Block>
        <div className="grid items-start gap-3 @sm:grid-cols-2">
          {text("went_well")}
          {text("was_hard")}
        </div>
        {open && (
          <Block title={t("debrief.next")}>
            <div role="group" aria-label={t("debrief.next")} className="flex flex-wrap gap-2">
              {STEPS.map((step) => (
                <button
                  key={step} type="button" aria-pressed={draft.step === step} onClick={() => type({ step: draft.step === step ? null : step })}
                  className={`${pill} ${draft.step === step ? "blue-pill" : "bg-raised"}`}
                >
                  {t(`debrief.next.${step}`)}
                </button>
              ))}
            </div>
            {draft.step === "round" && (
              <div className="grid gap-3 @sm:grid-cols-2">
                {planned.length > 0 && (
                  <label className="block space-y-1 @sm:col-span-2">
                    <span className="text-muted">{t("debrief.pick")}</span>
                    <select
                      value={pick ?? ""} className={field}
                      onChange={(event) => type({ pick: event.target.value === "new" ? "new" : Number(event.target.value) })}
                    >
                      {pick === undefined && <option value="" disabled>{t("debrief.pick.choose")}</option>}
                      {planned.map((one) => <option key={one.id} value={one.id}>{named(one)}</option>)}
                      {!mine && <option value="new">{t("debrief.pick.new")}</option>}
                    </select>
                  </label>
                )}
                <label className="block space-y-1">
                  <span className="text-muted">{t("debrief.round.kind")}</span>
                  <select value={kind} onChange={(event) => type({ kind: event.target.value as Round["kind"] })} className={field}>
                    {ROUND_KINDS.map((one) => <option key={one} value={one}>{t(`rounds.kind.${one}`)}</option>)}
                  </select>
                </label>
                <label className="block space-y-1">
                  <span className="text-muted">{t("debrief.round.date")}</span>
                  <input type="datetime-local" value={startsAt} onChange={(event) => type({ starts_at: event.target.value })} className={field} />
                </label>
              </div>
            )}
            {draft.step === "waiting" && (
              <label className="block space-y-1">
                <span className="text-muted">{t("debrief.answer_on")}</span>
                <input type="date" value={draft.answer_on} onChange={(event) => type({ answer_on: event.target.value })} className={field} />
              </label>
            )}
            {draft.step === "refusal" && <p className="text-muted">{t("debrief.refusal.hint", { undo: t("applications.refuse_undo") })}</p>}
          </Block>
        )}
      </fieldset>
      {(hard.length > 0 || told) && (
        <section aria-label={t("debrief.changes")} className="space-y-1 rounded-block border border-border p-4 text-sm text-muted [overflow-wrap:anywhere]">
          <h4 className="font-semibold text-text">{t("debrief.changes")}</h4>
          {hard.length > 0 && (
            <p>{t(`debrief.changes.hard.${hard.length === 1 ? "one" : "other"}`, { questions: hard.map(({ text }) => t("training.quoted", { text })).join(", ") })}</p>
          )}
          {told && <p>{t("debrief.changes.sheet", { again: t("prep_sheet.again") })}</p>}
        </section>
      )}
      {gone && <p role="alert" className="text-sm text-minus">{t("debrief.problem.gone")}</p>}
      {/* Refused meanwhile, its refusal is no longer to record: what failed no longer holds. */}
      {!gone && refusalFailed && refused && !other && draft.saved === JSON.stringify(values) && <p role="status" className="text-sm text-muted">{t("debrief.all_saved")}</p>}
      {!gone && shown && !(refusalFailed && refused) && (
        <p role="alert" className="text-sm text-minus">
          {t(shown)}
          {!refusalFailed && open && draft.step === "refusal" && ` ${t("debrief.problem.nor_refusal")}`}
        </p>
      )}
      {!gone && other && (
        <section aria-label={t("debrief.other")} className="space-y-2 rounded-block border border-unknown-border bg-unknown-bg p-4 text-sm [overflow-wrap:anywhere]">
          <h4 className="font-semibold text-unknown">{t("debrief.other")}</h4>
          {other.questions.map((question, n) => <p key={n}>{t("training.quoted", { text: question.text })}{question.hard && ` · ${t("training.mark.to_work_on")}`}</p>)}
          {(["went_well", "was_hard"] as const).map((name) => other[name] && (
            <p key={name} className="whitespace-pre-line">{[t(`debrief.${name}`), other[name]].join(" · ")}</p>
          ))}
          {other.next && (
            <p>{[t("debrief.next"), t(`debrief.next.${other.next.step}`), other.next.step === "waiting" && other.next.answer_on && formatDate(other.next.answer_on)].filter(Boolean).join(" · ")}</p>
          )}
          <div className="flex flex-wrap gap-2">
            <button type="button" onClick={() => { type({ version: other.version, saved: null }); setProblem(null); }} className={button}>{t("debrief.other.keep_mine")}</button>
            <button type="button" onClick={() => { setTyped(undefined); setProblem(null); }} className={button}>{t("debrief.other.take")}</button>
          </div>
        </section>
      )}
      <div className="flex flex-wrap gap-3">
        <button type="button" disabled={busy || gone || other !== null || mustPick} onClick={() => void save()} className={`${button} blue-pill`}>{t("correct.save")}</button>
        <button type="button" disabled={busy} onClick={onClose} className={button}>{t("debrief.later")}</button>
      </div>
    </div>
  );
}
