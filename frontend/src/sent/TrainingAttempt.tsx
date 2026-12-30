import { Fragment, type ReactNode } from "react";
import type { Attempt, Feedback } from "../api";
import Paragraphs from "../shared/Paragraphs";
import { serverMessage } from "../shared/lib/server-message";
import { useSettings } from "../shared/lib/settings";
import { useSpeakingTime } from "../shared/lib/speaking-time";
import { factChips } from "./PrepSheet";

const BOXES = {
  plain: ["border-border bg-surface", "text-muted"],
  works: ["border-plus-border bg-plus-bg", "text-plus"],
  to_correct: ["border-unknown-border bg-unknown-bg", "text-unknown"],
} as const;

/** A titled block of the training; aside: what stands at the right of its title. */
export function Block({ title, look = "plain", aside, children }: {
  title: string; look?: keyof typeof BOXES; aside?: ReactNode; children: ReactNode;
}) {
  const [box, label] = BOXES[look];
  return (
    <section aria-label={title} className={`space-y-2 rounded-block border p-4 text-sm [overflow-wrap:anywhere] ${box}`}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h4 className={`text-[13px] font-semibold tracking-wide uppercase ${label}`}>{title}</h4>
        {aside}
      </div>
      {children}
    </section>
  );
}

/** One attempt: the answer with its date and how long it takes to say, then its feedback, or why there
 * is none. n: its rank among the question's; again: what asks for the feedback again. */
export default function TrainingAttempt({ attempt, n, again }: { attempt: Attempt; n: number; again?: ReactNode }) {
  const { t, lookup, formatTime } = useSettings();
  const time = useSpeakingTime();
  const { feedback, error, running } = attempt;
  return (
    <div data-attempt={n} className="min-w-0 space-y-3">
      <Block
        title={`${t("training.attempt", { n })} · ${formatTime(attempt.created_at)}`}
        aside={<span className="text-muted">{time(attempt.answer)}</span>}
      >
        <Paragraphs text={attempt.answer} />
      </Block>
      {running && <p role="status" className="text-sm text-muted">{t("training.running")}</p>}
      {!running && error && (
        <>
          <p role="alert" className="text-sm text-minus [overflow-wrap:anywhere]">{t("training.failed", { error: serverMessage(error, lookup) })}</p>
          {again}
        </>
      )}
      {feedback && <Said feedback={feedback} />}
    </div>
  );
}

function Said({ feedback }: { feedback: Feedback }) {
  const { t } = useSettings();
  const after = (ids: string[]) => factChips(ids, feedback.facts).flatMap((fact) => [" ", fact]); // in the line of the sentence
  return (
    <>
      <Block title={t("training.works")} look="works"><p>{feedback.works}</p></Block>
      {feedback.to_correct.length > 0 && (
        <Block title={t("training.to_correct")} look="to_correct">
          {feedback.to_correct.map((item, at) => ("quotes" in item ? (
            <div key={at}>
              <p className="font-semibold">
                {t(`training.unproven.${item.quotes.length === 1 ? "one" : "other"}`, { quotes: item.quotes.map((text) => t("training.quoted", { text })).join(", ") })}
              </p>
              {item.facts.map((fact) => <p key={fact}>{t("training.fact_says", { fact: feedback.facts[fact] ?? fact })}{after([fact])}</p>)}
            </div>
          ) : (
            <div key={at}>
              <p className="font-semibold">{item.advice}</p>
              <p>{item.why}</p>
            </div>
          )))}
        </Block>
      )}
      <Block title={t("training.stronger")}>
        {feedback.stronger.length === 0
          ? <p className="text-muted">{t("training.no_stronger")}</p>
          : <p>{feedback.stronger.map((sentence, at) => <Fragment key={at}>{at > 0 && " "}{sentence.text}{after(sentence.facts)}</Fragment>)}</p>}
      </Block>
    </>
  );
}
