import { useState } from "react";
import type { FormReview, SentAnswers } from "./api";
import Paragraphs from "./Paragraphs";
import { usePdf } from "./PdfDialog";
import { useSettings } from "./settings";
import { button } from "./styles";

type Slot = FormReview["sent_files"][number];
type Group = SentAnswers["fields"][number]["group"];

// The personal fields' groups, column by column.
const COLUMNS: Group[][] = [["identity"], ["situation", "links"], ["short", "consent"]];
const LONG = 24; // characters past which a field takes a whole line of its group

function PdfFrame({ id, slot, title }: { id: number; slot: Slot; title: string }) {
  const { t } = useSettings();
  const { src, failed } = usePdf(id, slot);
  if (failed) return <p role="alert" className="text-sm text-minus">{t("validation.preview.error")}</p>;
  return src && <iframe src={src} title={title} className="h-110 w-full rounded-block border border-border" />;
}

const heading = "text-xs font-semibold uppercase tracking-wide text-muted";

/** What was sent outside ApplAI: the files, then the questions, then every personal field, then the notes. */
export default function SentApplication({
  id, files, answers, onFullScreen,
}: {
  id: number;
  files: Slot[];
  answers: SentAnswers | null;
  onFullScreen: (slot: Slot, name: string, from: HTMLElement) => void;
}) {
  const { t } = useSettings();
  const [copied, setCopied] = useState<number | null>(null);
  // An attached letter is shown as its PDF; one pasted in the form, as its text.
  const letter = files.includes("cover_letter") ? null : answers?.letter ?? null;
  const fields = answers?.fields ?? [];
  const columns = COLUMNS.map((groups) => groups.filter((group) => fields.some((f) => f.group === group)))
    .filter((groups) => groups.length > 0);

  return (
    <>
      {(files.length > 0 || letter) && (
        <section aria-labelledby="sent-files" className="space-y-3">
          <h3 id="sent-files" className={heading}>{t("validation.sent.files")}</h3>
          <div className="grid gap-4 sm:grid-cols-2">
            {files.map((slot) => {
              const name = t(`validation.sent.${slot}`);
              return (
                <div key={slot} className="space-y-3 rounded-block border border-border bg-surface p-3">
                  <div className="flex items-center justify-between gap-3">
                    <h4 className="font-semibold">{name}</h4>
                    <button type="button" className={button} onClick={(event) => onFullScreen(slot, name, event.currentTarget)}>
                      {t("validation.sent.full_screen")}<span className="sr-only"> {name}</span>
                    </button>
                  </div>
                  <PdfFrame id={id} slot={slot} title={name} />
                </div>
              );
            })}
            {letter && (
              <div className="space-y-3 rounded-block border border-border bg-surface p-3">
                <h4 className="font-semibold">{t("validation.sent.cover_letter")}</h4>
                <Paragraphs text={letter} className="h-110 overflow-auto rounded-block bg-raised p-4 text-sm" />
              </div>
            )}
          </div>
        </section>
      )}

      {answers && answers.questions.length > 0 && (
        <section aria-labelledby="sent-questions" className="space-y-3">
          <h3 id="sent-questions" className={heading}>{t("validation.sent.questions")}</h3>
          {answers.questions.map((question, index) => (
            <div key={index} className="space-y-3 rounded-block border border-border bg-surface p-4">
              <div className="flex items-start justify-between gap-3">
                <h4 className="font-semibold [overflow-wrap:anywhere]">{question.label}</h4>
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
        </section>
      )}

      {columns.length > 0 && (
        <section aria-labelledby="sent-fields" className="space-y-3">
          <h3 id="sent-fields" className={heading}>{t("validation.sent.fields")}</h3>
          <div
            className="grid gap-y-6 rounded-block border border-border bg-surface py-5"
            style={{ gridTemplateColumns: `repeat(${columns.length}, minmax(0, 1fr))` }}
          >
            {columns.map((groups, index) => (
              <div key={index} className={`space-y-6 px-5 ${index > 0 ? "border-l border-border" : ""}`}>
                {groups.map((group) => (
                  <div key={group}>
                    <h4 className="mb-3 border-b border-border pb-2 text-xs font-semibold uppercase tracking-wide">
                      {t(`validation.sent.group.${group}`)}
                    </h4>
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
        </section>
      )}

      {answers && answers.notes.length > 0 && (
        <details className="rounded-block border border-unknown-border px-4 py-3">
          <summary className="cursor-pointer text-sm font-semibold">{t("validation.sent.notes", { count: answers.notes.length })}</summary>
          <ul className="mt-2 list-disc space-y-1 pl-5 text-sm">
            {answers.notes.map((note, index) => <li key={index}>{note}</li>)}
          </ul>
        </details>
      )}
    </>
  );
}
