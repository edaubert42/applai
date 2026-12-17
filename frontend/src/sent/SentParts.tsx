import { useState } from "react";
import type { FormReview, SentAnswers } from "../api";
import Paragraphs from "../shared/Paragraphs";
import { usePdf } from "../shared/PdfDialog";
import { useSettings } from "../shared/lib/settings";
import { button } from "../shared/lib/styles";

export type Slot = FormReview["sent_files"][number];
type Group = SentAnswers["fields"][number]["group"];

// The personal fields' groups, column by column.
const COLUMNS: Group[][] = [["identity"], ["situation", "links"], ["short", "consent"]];
const LONG = 24; // characters past which a field takes a whole line of its group

export function PdfFrame({ id, slot, title }: { id: number; slot: Slot; title: string }) {
  const { t } = useSettings();
  const { src, failed } = usePdf(id, slot);
  if (failed) return <p role="alert" className="text-sm text-minus">{t("validation.preview.error")}</p>;
  return src && <iframe src={src} title={title} className="h-110 w-full rounded-block border border-border" />;
}

/** A PDF sent, with its « Plein écran » button. */
export function PdfCard({
  id, slot, onFullScreen,
}: { id: number; slot: Slot; onFullScreen: (slot: Slot, name: string, from: HTMLElement) => void }) {
  const { t } = useSettings();
  const name = t(`validation.sent.${slot}`);
  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between gap-3">
        <h3 className="font-semibold">{name}</h3>
        <button type="button" className={button} onClick={(event) => onFullScreen(slot, name, event.currentTarget)}>
          {t("validation.sent.full_screen")}<span className="sr-only"> {name}</span>
        </button>
      </div>
      <PdfFrame id={id} slot={slot} title={name} />
    </div>
  );
}

/** Each question's label and the answer as sent, with « Copier ». */
export function Questions({ questions }: { questions: { label: string; answer: string }[] }) {
  const { t } = useSettings();
  const [copied, setCopied] = useState<number | null>(null);
  return (
    <div className="space-y-3">
      {questions.map((question, index) => (
        <div key={index} className="space-y-3 rounded-block border border-border bg-surface p-4">
          <div className="flex items-start justify-between gap-3">
            <h3 className="font-semibold [overflow-wrap:anywhere]">{question.label}</h3>
            <button
              type="button" className={button}
              // A refused clipboard leaves the button as it was: nothing says copied.
              onClick={() => navigator.clipboard.writeText(question.answer).then(() => setCopied(index), () => {})}
            >
              {t(copied === index ? "validation.sent.copied" : "validation.sent.copy")}
            </button>
          </div>
          <Paragraphs text={question.answer} className="border-l-2 border-primary pl-3" />
        </div>
      ))}
    </div>
  );
}

/** The fields of an application sent by applAI: its form's, as sent. */
export function FieldList({ fields }: { fields: { label: string; value: string; unfilled: string | null }[] }) {
  const { t } = useSettings();
  return (
    <dl className="space-y-3 rounded-block border border-border bg-surface p-5">
      {fields.map((field, index) => (
        <div key={index}>
          <dt className="text-xs text-muted">{field.label}</dt>
          <dd className="[overflow-wrap:anywhere]">
            {field.value || <span className="text-muted">{field.unfilled ?? t("validation.field.empty")}</span>}
          </dd>
        </div>
      ))}
    </dl>
  );
}

/** What was sent outside applAI: every personal field in its group, then the candidate's notes. */
export function SentFields({ answers }: { answers: SentAnswers }) {
  const { t } = useSettings();
  const fields = answers.fields;
  const columns = COLUMNS.map((groups) => groups.filter((group) => fields.some((f) => f.group === group)))
    .filter((groups) => groups.length > 0);

  return (
    <div className="space-y-4">
      {columns.length > 0 && (
        <div
          className="grid gap-y-6 rounded-block border border-border bg-surface py-5"
          style={{ gridTemplateColumns: `repeat(${columns.length}, minmax(0, 1fr))` }}
        >
          {columns.map((groups, index) => (
            <div key={index} className={`space-y-6 px-5 ${index > 0 ? "border-l border-border" : ""}`}>
              {groups.map((group) => (
                <div key={group}>
                  <h3 className="mb-3 border-b border-border pb-2 text-xs font-semibold uppercase tracking-wide">
                    {t(`validation.sent.group.${group}`)}
                  </h3>
                  {group === "consent" ? (
                    <div className="space-y-2 text-sm">
                      {fields.filter((f) => f.group === group).map((field, i) => (
                        <label key={i} className="flex items-start gap-2">
                          {/* Drawn by hand: the browser greys a disabled box, ticked or not. */}
                          <span className="relative mt-0.5 flex size-4 shrink-0">
                            <input
                              type="checkbox" checked={field.checked === true} disabled readOnly
                              className="peer size-4 appearance-none rounded-[4px] border border-outline checked:border-primary checked:bg-primary"
                            />
                            <svg aria-hidden="true" viewBox="0 0 16 16" className="pointer-events-none absolute inset-0 hidden text-on-primary peer-checked:block">
                              <path d="M4 8.5l2.5 2.5L12 5.5" fill="none" stroke="currentColor" strokeWidth={2} />
                            </svg>
                          </span>
                          <span className={field.checked ? "" : "text-muted"}>
                            {field.label}
                            {field.required && (
                              <span className="ml-2 rounded-pill border border-outline px-2 text-xs text-muted">{t("validation.sent.required")}</span>
                            )}
                          </span>
                        </label>
                      ))}
                    </div>
                  ) : (
                    <dl className="grid grid-cols-2 gap-x-4 gap-y-3">
                      {fields.filter((f) => f.group === group).map((field, i) => (
                        <div key={i} className={field.label.length > LONG || field.value.length > LONG ? "col-span-2" : ""}>
                          <dt className="text-xs text-muted">{field.label}</dt>
                          <dd className="[overflow-wrap:anywhere]">
                            {field.value || <span className="text-muted">{t("validation.field.empty")}</span>}
                          </dd>
                        </div>
                      ))}
                    </dl>
                  )}
                </div>
              ))}
            </div>
          ))}
        </div>
      )}

      {answers.notes.length > 0 && (
        <details className="rounded-block border border-unknown-border px-4 py-3">
          <summary className="cursor-pointer text-sm font-semibold">{t("validation.sent.notes", { count: answers.notes.length })}</summary>
          <ul className="mt-2 list-disc space-y-1 pl-5 text-sm">
            {answers.notes.map((note, index) => <li key={index}>{note}</li>)}
          </ul>
        </details>
      )}
    </div>
  );
}
