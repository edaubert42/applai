import type { ReactNode } from "react";
import { api, type PrepSheet as Sheet, type Round } from "../api";
import OneClickButton from "../shared/OneClickButton";
import { serverMessage } from "../shared/lib/server-message";
import { type MessageKey, useSettings } from "../shared/lib/settings";
import { orGone } from "./RoundButton";

const LOOKS = {
  plain: ["border-border bg-surface", "text-muted"],
  strengths: ["border-plus-border bg-plus-bg", "text-plus"],
  gaps: ["border-unknown-border bg-unknown-bg", "text-unknown"],
} as const;

/** The facts named, each a chip with its text on hover. */
export const factChips = (ids: string[], texts: Record<string, string>) => ids.map((fact) => (
  <span key={fact} title={texts[fact]} className="inline-block rounded-pill bg-raised px-2 font-semibold whitespace-nowrap text-link">{fact}</span>
));

/** The prep sheet of a round, or why there is none, with « Refaire la fiche » while one can be prepared
 * (open: the round is planned, its application not refused). shown: unfolded at first. */
export default function PrepSheet({ id, round, open, shown, onChanged }: {
  id: number; round: Round; open: boolean; shown: boolean; onChanged: () => void;
}) {
  const { t, lookup } = useSettings();
  const { prep_sheet: sheet, prep_error: error, preparing } = round;
  return (
    <div className="space-y-3 text-sm">
      {open && preparing && <p role="status" className="text-muted">{t("prep_sheet.preparing")}</p>}
      {open && !preparing && error && (
        <p role="alert" className="text-minus [overflow-wrap:anywhere]">
          {t(sheet ? "prep_sheet.failed_again" : "prep_sheet.failed", { error: serverMessage(error, lookup) })}
        </p>
      )}
      {open && !preparing && !error && !sheet && <p className="text-muted">{t("prep_sheet.none")}</p>}
      {sheet && (
        <details open={shown}>
          <summary className="cursor-pointer py-2.5 text-base font-semibold">{t("prep_sheet.title")}</summary>
          <div className="@container mt-3 space-y-3">
            {sheet.kind !== round.kind && (
              <p role="note" className="text-unknown">{t("prep_sheet.other_kind", { kind: t(`rounds.kind.${sheet.kind}`) })}</p>
            )}
            <Parts id={round.id} sheet={sheet} />
          </div>
        </details>
      )}
      {open && !preparing && (
        <OneClickButton call={() => orGone(api.prepareAgain(id, round.id))} label="prep_sheet.again" failure="prep_sheet.not_asked" onDone={onChanged} />
      )}
    </div>
  );
}

function Parts({ id, sheet }: { id: number; sheet: Sheet }) {
  const { t } = useSettings();
  const facts = (ids: string[]) => factChips(ids, sheet.facts);
  const after = (ids: string[]) => facts(ids).flatMap((fact) => [" ", fact]); // in the line of the sentence
  const block = (name: "checks" | "strengths" | "gaps" | "questions" | "to_ask", body: ReactNode, count?: number) => {
    const [box, label] = LOOKS[name === "strengths" || name === "gaps" ? name : "plain"];
    return (
      <section aria-labelledby={`prep-${id}-${name}`} className={`space-y-2 rounded-block border p-4 [overflow-wrap:anywhere] ${box}`}>
        <div className={`flex items-center justify-between gap-2 text-[13px] font-semibold ${label}`}>
          <h4 id={`prep-${id}-${name}`} className="tracking-wide uppercase">{t(`prep_sheet.${name}` satisfies MessageKey)}</h4>
          {count !== undefined && (
            <span className="shrink-0 rounded-pill bg-raised px-3 py-1 text-text">{t(`prep_sheet.count.${count === 1 ? "one" : "other"}`, { n: count })}</span>
          )}
        </div>
        {body}
      </section>
    );
  };
  const strengths = sheet.requirements.flatMap((item) => ("sentences" in item ? [item] : []));
  const gaps = sheet.requirements.flatMap((item) => ("to_confirm" in item ? [item] : []));
  return (
    <>
      {block("checks", <p>{sheet.checks}</p>)}
      <div className="grid gap-3 items-start @sm:grid-cols-2 @sm:*:only:col-span-2">
      {strengths.length > 0 && block("strengths", strengths.map((item, at) => (
        <div key={at}>
          <p className="font-semibold">{item.requirement}</p>
          {item.sentences.map((sentence, n) => <p key={n}>{sentence.text}{after(sentence.facts)}</p>)}
        </div>
      )))}
      {gaps.length > 0 && block("gaps", gaps.map((item, at) => (
        <div key={at}>
          <p className="font-semibold">{item.requirement}</p>
          {item.to_confirm.length === 0 && <p className="text-muted">{t("prep_sheet.gap")}</p>}
          {item.to_confirm.map((fact) => (
            <p key={fact} className="text-muted">{t("prep_sheet.gap_to_confirm", { fact: sheet.facts[fact] ?? fact })}{after([fact])}</p>
          ))}
        </div>
      )))}
      </div>
      {block("questions", sheet.questions.map((item, at) => (
        <div key={at} data-question className="flex items-start justify-between gap-3">
          <p>{item.question}</p>
          {item.facts.length > 0 && <span className="flex max-w-1/3 shrink-0 flex-wrap justify-end gap-1">{facts(item.facts)}</span>}
        </div>
      )), sheet.questions.length)}
      {block("to_ask", sheet.to_ask.map((question, at) => <p key={at}>{question}</p>))}
    </>
  );
}
