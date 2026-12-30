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
  const facts = (ids: string[]) => ids.length > 0 && (
    <span className="mt-1 flex flex-wrap gap-1">
      {ids.map((fact) => <span key={fact} title={sheet.facts[fact]} className="rounded-pill bg-raised px-2 py-0.5 font-semibold text-link">{fact}</span>)}
    </span>
  );
  const block = (name: "checks" | "strengths" | "gaps" | "questions" | "to_ask", body: ReactNode, count?: number) => {
    const [box, label] = LOOKS[name === "strengths" || name === "gaps" ? name : "plain"];
    return (
      <section aria-labelledby={`prep-${id}-${name}`} className={`space-y-2 rounded-block border p-4 [overflow-wrap:anywhere] ${box}`}>
        <div className={`flex justify-between gap-2 text-[13px] font-semibold ${label}`}>
          <h4 id={`prep-${id}-${name}`} className="tracking-wide uppercase">{t(`prep_sheet.${name}` satisfies MessageKey)}</h4>
          {count !== undefined && <span data-count>{count}</span>}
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
      <div className="grid gap-3 @md:grid-cols-2 @md:*:only:col-span-2">
      {strengths.length > 0 && block("strengths", strengths.map((item, at) => (
        <div key={at}>
          <p className="font-semibold">{item.requirement}</p>
          {item.sentences.map((sentence, n) => <p key={n}>{sentence.text}{facts(sentence.facts)}</p>)}
        </div>
      )))}
      {gaps.length > 0 && block("gaps", gaps.map((item, at) => (
        <div key={at}>
          <p className="font-semibold">{item.requirement}</p>
          {item.to_confirm.length === 0 && <p className="text-muted">{t("prep_sheet.gap")}</p>}
          {item.to_confirm.map((fact) => (
            <p key={fact} className="text-muted">{t("prep_sheet.gap_to_confirm", { fact: sheet.facts[fact] ?? fact })}{facts([fact])}</p>
          ))}
        </div>
      )))}
      </div>
      {block("questions", sheet.questions.map((item, at) => <p key={at}>{item.question}{facts(item.facts)}</p>), sheet.questions.length)}
      {block("to_ask", sheet.to_ask.map((question, at) => <p key={at}>{question}</p>))}
    </>
  );
}
