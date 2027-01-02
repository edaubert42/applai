import { type Dispatch, type SetStateAction, useCallback, useEffect, useRef, useState } from "react";
import { ApiError, api, type Mark, type Round, type Training as Loaded, type TrainingLanguage, type TrainingQuestion } from "../api";
import OneClickButton from "../shared/OneClickButton";
import { serverMessage } from "../shared/lib/server-message";
import { type MessageKey, useSettings } from "../shared/lib/settings";
import { useSpeakingTime } from "../shared/lib/speaking-time";
import { button } from "../shared/lib/styles";
import TrainingAttempt, { Block } from "./TrainingAttempt";

const POLL_MS = 2000; // while an agent writes a feedback or a translation
const LANGUAGES = ["fr", "en"] as const;
const MARKS = { ready: "border-plus-border bg-plus-bg text-plus", to_work_on: "border-unknown-border bg-unknown-bg text-unknown" } as const;
const field = "min-h-11 w-full min-w-0 rounded-block border border-outline bg-background px-4 py-2";

type Problem = Extract<MessageKey, `training.problem.${string}`>;
const PROBLEMS: Record<number, Problem> = {
  404: "training.problem.gone", 409: "training.problem.refused", 503: "training.problem.off",
};
const problemOf = (error: unknown): Problem => {
  if (error instanceof ApiError && error.detail === "application_archived") return "training.problem.archived";
  return (error instanceof ApiError && PROBLEMS[error.status]) || "training.problem.failed";
};

const waits = (question: TrainingQuestion) => question.translating || question.attempts.some((attempt) => attempt.running);

/** The training on a round: one question at a time, the candidate's answer, then its feedback. It opens on
 * the question to go on with, as the server says, and follows what the agents write. onBack closes it;
 * onChanged: the application moved meanwhile, the board loads again. typed: the answer being typed at
 * each question, held by the caller so that closing the training loses none. */
export default function Training({ id, round, typed, setTyped, onBack, onChanged }: {
  id: number; round: Round; typed: Record<number, string>; setTyped: Dispatch<SetStateAction<Record<number, string>>>;
  onBack: () => void; onChanged: () => void;
}) {
  const { t, lookup, formatTime } = useSettings();
  const time = useSpeakingTime();
  const [training, setTraining] = useState<Loaded | null>(null);
  const [unread, setUnread] = useState<"training.unread" | "training.problem.gone" | null>(null); // why the last load failed
  const [at, setAt] = useState<number | null>(null); // the question shown, by its id
  const [language, setLanguage] = useState<TrainingLanguage>("fr");
  // By question: whether a new attempt is written or the last one shown.
  const [writing, setWriting] = useState<Record<number, boolean>>({});
  const [comparing, setComparing] = useState<number | null>(null); // an earlier attempt
  const [adding, setAdding] = useState<string | null>(null); // the candidate's question, while typed
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  const back = useRef<HTMLButtonElement>(null);
  const asked = useRef(0); // the last load asked for: an earlier one that comes late is dropped
  const opened = useRef(false);

  const load = useCallback((): Promise<Loaded | null> => {
    const mine = ++asked.current;
    return api.training(id, round.id).then(
      (loaded) => {
        if (mine !== asked.current) return loaded;
        setTraining(loaded);
        setUnread(null);
        if (!opened.current && loaded.questions.length > 0) {
          opened.current = true; // from then on the candidate chooses the question
          setAt(loaded.next ?? loaded.questions[0]?.id ?? null);
          setLanguage(loaded.questions[0]?.language ?? "fr");
        }
        return loaded;
      },
      (error: unknown) => {
        const gone = error instanceof ApiError && error.status === 404;
        if (mine === asked.current) setUnread(gone ? "training.problem.gone" : "training.unread");
        return null;
      },
    );
  }, [id, round.id]);

  useEffect(() => { void load(); }, [load]);
  useEffect(() => back.current?.focus(), []);
  const waiting = training?.questions.some(waits) ?? false;
  useEffect(() => {
    if (!waiting) return;
    const timer = setInterval(() => void load(), POLL_MS);
    return () => clearInterval(timer);
  }, [waiting, load]);

  const questions = training?.questions ?? [];
  const question = questions.find((q) => q.id === at) ?? questions.find((q) => q.id === training?.next) ?? questions[0];

  // The question in the language chosen: asked for once, then by the candidate's click.
  const missing = question && question.language !== language && question.translation === null ? question : undefined;
  const untried = missing && !missing.translating && missing.translation_error === null ? missing.id : null;
  const translated = useRef(new Set<number>());
  const [refused, setRefused] = useState<ReadonlySet<number>>(new Set()); // the questions whose ask did not go through
  const translate = useCallback((questionId: number) => api.translateQuestion(id, round.id, questionId), [id, round.id]);
  useEffect(() => {
    if (untried === null || translated.current.has(untried)) return;
    translated.current.add(untried);
    translate(untried).then(() => void load(), () => setRefused((old) => new Set(old).add(untried)));
  }, [untried, translate, load]);

  /** A write, then the training as it is now. landed: what a write whose answer was lost shows there. */
  async function act(call: () => Promise<void>, done: () => void = () => {}, landed: (now: Loaded) => boolean = () => false) {
    if (busy) return; // clicked again while the call is on its way
    setBusy(true);
    setProblem(null);
    try {
      await call();
      done();
      await load();
    } catch (error) {
      const now = await load();
      if (now && landed(now)) done();
      else setProblem(problemOf(error));
      if (error instanceof ApiError) onChanged();
    }
    setBusy(false);
  }

  const show = (questionId: number) => {
    setAt(questionId);
    setComparing(null);
    setProblem(null);
  };
  const write = (questionId: number, on: boolean) => setWriting((old) => ({ ...old, [questionId]: on }));

  function send(asks: TrainingQuestion, answer: string) {
    const before = asks.attempts.length;
    void act(
      () => api.answerQuestion(id, round.id, asks.id, answer),
      () => {
        setTyped((old) => ({ ...old, [asks.id]: "" }));
        write(asks.id, false);
      },
      (now) => {
        const attempts = now.questions.find((q) => q.id === asks.id)?.attempts ?? [];
        return attempts.length > before && attempts.at(-1)?.answer === answer;
      },
    );
  }

  function setMark(questionId: number, mark: Mark | null) {
    void act(
      () => api.markQuestion(id, round.id, questionId, mark),
      undefined,
      (now) => now.questions.find((q) => q.id === questionId)?.mark === mark,
    );
  }

  function askAgain(questionId: number, attemptId: number) {
    void act(
      () => api.askFeedbackAgain(id, round.id, attemptId),
      undefined,
      (now) => {
        const attempt = now.questions.find((q) => q.id === questionId)?.attempts.find((one) => one.id === attemptId);
        return !!attempt && (attempt.running || attempt.feedback !== null);
      },
    );
  }

  const heading = `${t("training.title")} · ${t(`rounds.kind.${round.kind}`)}`;
  const position = question ? questions.indexOf(question) : -1;
  const last = question?.attempts.at(-1);
  const answering = question && (writing[question.id] ?? (!!typed[question.id] || !last?.here));
  const answer = question ? (typed[question.id] ?? question.suggested ?? "") : "";
  const following = questions[position + 1]?.id ?? (training?.next !== question?.id ? training?.next : null) ?? null;
  const compared = question?.attempts.find((attempt) => attempt.id === comparing);

  return (
    <div
      className="@container space-y-4"
      onKeyDown={(event) => {
        if (event.key !== "Escape") return;
        event.stopPropagation(); // never closes the panel, with an answer typed in it
        if (!answer && !adding) onBack();
      }}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <button ref={back} type="button" onClick={onBack} className={button}>{t("training.back")}</button>
        <h3 className="font-semibold">{heading}</h3>
      </div>
      {!training && !unread && <p role="status" className="text-muted">{t("screen.loading")}</p>}
      {unread && (
        <div className="space-y-2">
          <p role="alert" className="text-sm text-minus">{t(unread)}</p>
          {unread === "training.unread" && <button type="button" onClick={() => void load()} className={button}>{t("training.unread.retry")}</button>}
        </div>
      )}
      {training && !question && <p className="text-muted">{t("training.none")}</p>}
      {question && (
        <>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-sm text-muted">{t("training.position", { n: position + 1, count: questions.length })}</p>
            <div role="group" aria-label={t("training.language")} className="flex gap-1 rounded-pill bg-raised p-1">
              {LANGUAGES.map((name) => (
                <button
                  key={name} type="button" lang={name} aria-pressed={name === language} onClick={() => setLanguage(name)}
                  className={`min-h-11 cursor-pointer rounded-pill px-4 font-medium focus-visible:outline-2 focus-visible:outline-link ${name === language ? "blue-pill" : "text-muted hover:text-text"}`}
                >
                  {t(`training.language.${name}`)}
                </button>
              ))}
            </div>
          </div>
          <div className="flex gap-1.5">
            {questions.map((q, n) => (
              <button
                key={q.id} type="button" aria-label={t("training.go_to", { n: n + 1 })} aria-current={q === question ? "step" : undefined}
                onClick={() => show(q.id)}
                className="flex min-h-11 flex-1 cursor-pointer items-center focus-visible:outline-2 focus-visible:outline-link"
              >
                <span data-done={q.done} className={`h-1.5 w-full rounded-pill ${q === question ? "bg-score" : q.done ? "bg-status-green" : "bg-border"}`} />
              </button>
            ))}
          </div>
          <Block
            title={round.person ? t("training.asks", { person: round.person }) : t("training.asked")}
            aside={question.origin !== "sheet" && <span className="rounded-pill bg-raised px-3 py-1 text-muted">{t(`training.origin.${question.origin}`)}</span>}
          >
            <p lang={missing ? question.language : language} className="text-lg font-semibold">
              {t("training.quoted", { text: missing || question.language === language ? question.text : (question.translation ?? question.text) })}
            </p>
            {missing && (missing.translating || (!missing.translation_error && !refused.has(missing.id))) && (
              <p role="status" className="text-muted">{t("training.translating")}</p>
            )}
            {missing && !missing.translating && (missing.translation_error || refused.has(missing.id)) && (
              <>
                {missing.translation_error && (
                  <p role="alert" className="text-minus">{t("training.untranslated", { error: serverMessage(missing.translation_error, lookup) })}</p>
                )}
                <OneClickButton
                  key={missing.id} label="training.translate" failure="training.problem.failed"
                  call={() => translate(missing.id).then(() => setRefused((old) => new Set([...old].filter((one) => one !== missing.id))))}
                  onDone={() => void load()}
                />
              </>
            )}
          </Block>
          {answering ? (
            <Block
              title={`${t("training.your_answer")} · ${t("training.attempt", { n: question.attempts.length + 1 })}`}
              aside={<span data-time className="text-muted">{time(answer)}</span>}
            >
              <textarea
                key={question.id} aria-label={t("training.your_answer")} placeholder={t("training.hint")} rows={6} maxLength={10_000} value={answer}
                onChange={(event) => setTyped((old) => ({ ...old, [question.id]: event.target.value }))} className={field}
              />
              <div className="flex flex-wrap gap-2">
                <button type="button" disabled={busy || !answer.trim()} onClick={() => send(question, answer.trim())} className={`${button} blue-pill`}>
                  {t("training.send")}
                </button>
                {last && (
                  <button type="button" onClick={() => write(question.id, false)} className={button}>
                    {t("training.see", { n: question.attempts.length })}
                  </button>
                )}
              </div>
            </Block>
          ) : last && (
            <>
              <div className={compared ? "grid items-start gap-3 @sm:grid-cols-2" : ""}>
                {compared && <TrainingAttempt attempt={compared} n={question.attempts.indexOf(compared) + 1} />}
                <TrainingAttempt
                  attempt={last} n={question.attempts.length}
                  again={last.here && (
                    <button type="button" disabled={busy} onClick={() => askAgain(question.id, last.id)} className={button}>
                      {t("training.ask_again")}
                    </button>
                  )}
                />
              </div>
              <ul className="space-y-1 text-sm text-muted">
                {question.attempts.slice(0, -1).map((attempt, n) => (
                  <li key={attempt.id} className="flex items-center gap-3">
                    {t("training.attempt_at", { n: n + 1, at: formatTime(attempt.created_at) })}
                    <button
                      type="button" aria-label={`${t(comparing === attempt.id ? "training.stop_comparing" : "training.compare")} · ${t("training.attempt", { n: n + 1 })}`}
                      onClick={() => setComparing(comparing === attempt.id ? null : attempt.id)}
                      className="min-h-11 cursor-pointer font-semibold text-link focus-visible:outline-2 focus-visible:outline-link"
                    >
                      {t(comparing === attempt.id ? "training.stop_comparing" : "training.compare")}
                    </button>
                  </li>
                ))}
              </ul>
            </>
          )}
          <div role="group" aria-label={t("training.marks")} className="flex flex-wrap justify-end gap-2">
            {(Object.keys(MARKS) as Mark[]).map((mark) => (
              <button
                key={mark} type="button" disabled={busy} aria-pressed={question.mark === mark}
                onClick={() => setMark(question.id, question.mark === mark ? null : mark)}
                className={`min-h-11 cursor-pointer rounded-pill border px-4 font-medium focus-visible:outline-2 focus-visible:outline-link disabled:opacity-50 ${question.mark === mark ? MARKS[mark] : "border-raised bg-raised"}`}
              >
                <span aria-hidden="true">{question.mark === mark ? "✓ " : null}</span>
                {t(`training.mark.${mark}`)}
              </button>
            ))}
          </div>
          {training?.next === null && <p role="status" className="text-sm text-muted">{t("training.over")}</p>}
          <div className="flex flex-wrap gap-2">
            {following !== null && (
              <button type="button" onClick={() => show(following)} className={`${button} ${answering ? "" : "blue-pill"}`}>{t("training.next")}</button>
            )}
            {!answering && (
              <button type="button" onClick={() => { setComparing(null); write(question.id, true); }} className={button}>{t("training.again")}</button>
            )}
          </div>
        </>
      )}
      {problem && problem !== unread && <p role="alert" className="text-sm text-minus">{t(problem)}</p>}
      {training && (adding === null ? (
        <button type="button" onClick={() => setAdding("")} className={button}>{t("training.add")}</button>
      ) : (
        <form
          className="space-y-2"
          onSubmit={(event) => {
            event.preventDefault();
            const text = adding.trim();
            const before = questions.length;
            if (text) void act(() => api.addQuestion(id, round.id, text, language), () => setAdding(null), (now) => now.questions.length > before && now.questions.some((q) => q.text === text));
          }}
        >
          <label className="block space-y-1">
            <span className="text-sm text-muted">{t("training.add.label")}</span>
            <input autoFocus value={adding} maxLength={500} onChange={(event) => setAdding(event.target.value)} className={field} />
          </label>
          <div className="flex flex-wrap gap-2">
            <button type="submit" disabled={busy || !adding.trim()} className={button}>{t("training.add")}</button>
            <button type="button" onClick={() => setAdding(null)} className={button}>{t("decline.cancel")}</button>
          </div>
        </form>
      ))}
    </div>
  );
}
