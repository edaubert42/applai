import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, DROP_REASONS, api, type FillChoice, type FormReview, type Row } from "../api";
import DeclinePanel from "../shared/DeclinePanel";
import { useDemo } from "../shared/lib/demo";
import Paragraphs from "../shared/Paragraphs";
import PdfDialog from "../shared/PdfDialog";
import { LOCK_FAILED, serverMessage } from "../shared/lib/server-message";
import { useSettings } from "../shared/lib/settings";
import { button } from "../shared/lib/styles";

const FILL_AGAIN_POLL_MS = 3000;

/** Ref of a question that opens under the buttons, at the bottom of a long screen: shown whole as it opens. */
const intoView = (question: HTMLElement | null) => question?.scrollIntoView?.({ block: "nearest" });

function EyeIcon() {
  return (
    <svg
      data-icon="eye"
      aria-hidden="true"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={2}
      strokeLinecap="round"
      strokeLinejoin="round"
      className="size-5 shrink-0"
    >
      <path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z" />
      <circle cx="12" cy="12" r="3" />
    </svg>
  );
}

/** A required choice the form_filler left blank, asked with the field's own options: the answer
 * fills it when the application is resumed and is kept as a base answer (POST /choices/{field}). */
function ChoiceQuestion({ id, choice, multiple, onSaved }: {
  id: number; choice: FillChoice; multiple: boolean; onSaved: () => void;
}) {
  const { t } = useSettings();
  const [chosen, setChosen] = useState<string[]>(choice.options ?? []);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const toggle = (option: string) => setChosen((old) =>
    !multiple ? [option] : old.includes(option) ? old.filter((o) => o !== option) : [...old, option]);
  const save = () => {
    setBusy(true);
    setFailed(false);
    api.answerChoice(id, choice.field, chosen).then(onSaved, () => setFailed(true)).finally(() => setBusy(false));
  };
  return (
    <fieldset className="space-y-2 rounded-block border border-unknown-border bg-unknown-bg p-4 text-sm">
      <legend className="font-semibold [overflow-wrap:anywhere]">{choice.label}</legend>
      {(choice.asked ?? []).map((option) => (
        <label key={option} className="flex cursor-pointer items-center gap-2">
          <input type={multiple ? "checkbox" : "radio"} name={`choice-${choice.field}`} checked={chosen.includes(option)} onChange={() => toggle(option)} />
          <span className="[overflow-wrap:anywhere]">{option}</span>
        </label>
      ))}
      {choice.options !== null && <p className="text-muted">{t("validation.choices.answered")}</p>}
      {failed && <p role="alert" className="text-minus">{t("validation.choices.answer_failed")}</p>}
      <button type="button" disabled={busy || chosen.length === 0} onClick={save} className={button}>{t("validation.choices.answer")}</button>
    </fieldset>
  );
}

/** A required street field no source fills, asked as free text: the answer fills it when the
 * application is resumed and is kept as a base answer (POST /street). */
function StreetQuestion({ id, label, onSaved }: { id: number; label: string; onSaved: () => void }) {
  const { t } = useSettings();
  const [value, setValue] = useState("");
  const [busy, setBusy] = useState(false);
  const [state, setState] = useState<"idle" | "saved" | "failed">("idle");
  const save = () => {
    setBusy(true);
    setState("idle");
    api.answerStreet(id, value).then(() => { setState("saved"); onSaved(); }, () => setState("failed")).finally(() => setBusy(false));
  };
  return (
    <div className="space-y-2 rounded-block border border-unknown-border bg-unknown-bg p-4 text-sm">
      <label className="block space-y-2">
        <span className="block font-semibold [overflow-wrap:anywhere]">{label}</span>
        <input type="text" value={value} maxLength={200} onChange={(e) => setValue(e.target.value)} className="w-full rounded-block border border-unknown-border bg-surface px-3 py-2" />
      </label>
      {state === "saved" && <p className="text-muted">{t("validation.street.answered")}</p>}
      {state === "failed" && <p role="alert" className="text-minus">{t("validation.street.answer_failed")}</p>}
      <button type="button" disabled={busy || value.trim() === ""} onClick={save} className={button}>{t("validation.street.answer")}</button>
    </div>
  );
}

/** Final validation: review problems, filled fields, attached PDFs, screenshot, and gates. */
export default function FinalValidationScreen({
  row, onBack, onDone, onReopen,
}: { row: Row; onBack: () => void; onDone: () => void; onReopen: () => void }) {
  const { t, lookup } = useSettings();
  const demo = useDemo();
  const id = row.id;
  const [review, setReview] = useState<FormReview | null>(null);
  const [failed, setFailed] = useState(id === null);
  const [corrected, setCorrected] = useState<number[]>([]);
  const [busy, setBusy] = useState(false);
  // Why the last action failed, in the candidate's language.
  const [actionFailed, setActionFailed] = useState<string | null>(null);
  const [confirmDrop, setConfirmDrop] = useState(false);
  const [confirmReopen, setConfirmReopen] = useState(false);
  // Bumped when a fill again ends, so the browser fetches the new tab's screenshot.
  const [shot, setShot] = useState(0);
  // The PDF shown in a dialog, and the eye to give the focus back to.
  const [preview, setPreview] = useState<{ slot: string; name: string } | null>(null);
  const eye = useRef<HTMLElement | null>(null);
  const closePreview = useCallback(() => {
    setPreview(null);
    eye.current?.focus();
  }, []);

  useEffect(() => {
    if (id === null) return;
    let current = true;
    api.formReview(id).then(
      (loaded) => current && setReview(loaded),
      () => current && setFailed(true),
    );
    return () => { current = false; };
  }, [id]);

  // A fill again in Chrome that failed keeps its ask until the next one (applai.form_filler): not waited for.
  const waiting = review?.fill_again === true && review.fill_error === null;
  // A form filled again is reviewed again in reviewed: no problems nor error until it is done.
  const reviewing = !waiting && review?.state === "reviewed" && review.problems === null && review.review_error === null;
  // The extension sends an authorized one: read till it is sent, or says why not.
  const sending = review?.state === "validated" && review.send_authorized;
  useEffect(() => {
    if (id === null || (!waiting && !reviewing && !sending)) return;
    const timer = setInterval(() => {
      api.formReview(id).then((loaded) => {
        setReview(loaded);
        if (waiting && !loaded.fill_again) setShot((n) => n + 1);
      }, () => {});
    }, FILL_AGAIN_POLL_MS);
    return () => clearInterval(timer);
  }, [id, waiting, reviewing, sending]);

  /** What the form_filler's pick rests on, in the candidate's words; targets and base answers
   * by their name only, their text is JSON. */
  function restsOn({ rests_on: id, text }: FillChoice): string {
    const value = text ?? "";
    if (id === "offer.contract_type") return t("validation.choices.contract", { contract: lookup(`contract.${value}`) ?? value });
    if (id === "offer.source") return t("validation.choices.source", { source: value });
    if (id === "city") return t("validation.choices.city", { city: value });
    if (id === "targets") return t("validation.choices.targets");
    if (id === "base_answers") return t("validation.choices.base_answers");
    if (id === "employers") return t("validation.choices.employers");
    if (id === "candidate") return t("validation.choices.candidate");
    return t("validation.choices.fact", { id: id ?? "", text: value });
  }
  const asked = review?.choices?.filter((c) => c.asked !== null) ?? [];
  const picked = review?.choices?.filter((c) => c.asked === null && c.options !== null) ?? [];
  const blank = review?.choices?.filter((c) => c.asked === null && c.options === null) ?? [];

  const toggle = (field: number) =>
    setCorrected((old) => (old.includes(field) ? old.filter((i) => i !== field) : [...old, field]));

  function run(work: () => Promise<void>, after: () => void) {
    if (busy) return;
    setBusy(true);
    setActionFailed(null);
    work().then(
      () => { setBusy(false); after(); },
      (error: unknown) => {
        setBusy(false);
        // A refusal the API words with a message code, or a failure with no reason to show.
        const code = error instanceof ApiError && typeof error.detail === "string" ? error.detail : "";
        setActionFailed(lookup(`message.${code}`) ?? t("validation.action_failed"));
        if (code === "validation_stale" && id !== null) api.formReview(id).then(setReview, () => {});
      },
    );
  }

  const stateLabel = review && (lookup(`applications.state.${review.state}`) ?? review.state);
  const canDrop = review !== null && review.state !== "sent" && review.state !== "dropped";
  // A form filled once, whose tab the candidate may have closed (applai.browser).
  // A form filled again whose review failed: reviewed, no problems, an error (POST /review).
  const canRetryReview = review?.state === "reviewed" && review.problems === null && review.review_error !== null;
  const isFilled = review !== null && ["filled", "reviewed", "form_checked", "validated"].includes(review.state);
  const tabLost = review?.fill_error === LOCK_FAILED; // closed since the fill: no news once sent or dropped
  const canFillAgain = isFilled && !review.copilot_tab_closed; // applAI cannot open the candidate's tab (409)
  // « Tout est bon, envoyer » records the steps still missing before the send (POST /validate-and-authorize).
  // The answers reopen before the form is validated, never after (POST /reopen-answers).
  const canReopen = !demo && review !== null && ["reviewed", "form_checked"].includes(review.state);
  const canAuthorize = review !== null && ["reviewed", "form_checked", "validated"].includes(review.state);

  return (
    <div className="mx-auto max-w-215 space-y-6">
      <button type="button" onClick={onBack} className={button}>{t("correct.back")}</button>
      {failed && <p role="alert" className="text-minus">{t("validation.error")}</p>}
      {review && id !== null && (
        <>
          <header className="space-y-2">
            <div className="flex flex-wrap items-center gap-3">
              <h2 className="text-xl font-semibold [overflow-wrap:anywhere]">{review.title}</h2>
              {stateLabel && <span className="rounded-pill bg-raised px-3 py-1 text-sm">{stateLabel}</span>}
            </div>
            <p className="text-muted [overflow-wrap:anywhere]">{review.company}</p>
            <div className="flex flex-wrap gap-3 pt-1">
              <a href={review.url} target="_blank" rel="noreferrer" className={button}>{t("applications.offer")}</a>
              {review.form_url && (
                <a href={review.form_url} target="_blank" rel="noreferrer" className={button}>{t("applications.form")}</a>
              )}
            </div>
          </header>

          {review.review_error && (
            <div className="flex flex-wrap items-center gap-3">
              <p role="alert" className="text-sm text-minus">{t("validation.review_error", { error: serverMessage(review.review_error, lookup) })}</p>
              {canRetryReview && (
                <button
                  type="button" disabled={busy} className={button}
                  // The poll above loads the new problems, or the new error.
                  onClick={() => run(() => api.retryStage(id, "review"), () => setReview((old) => old && { ...old, review_error: null }))}
                >
                  {t("validation.review_retry")}
                </button>
              )}
            </div>
          )}
          {canDrop && review.offer_closed && (
            <p role="note" className="rounded-block border border-unknown-border bg-unknown-bg px-3 py-2 text-sm text-unknown">
              {t("applications.offer_closed")}
            </p>
          )}
          {review.send_error && (
            <p role="alert" className="text-sm text-minus">{t("validation.send_error", { error: serverMessage(review.send_error, lookup) })}</p>
          )}
          {review.fill_error && (isFilled || !tabLost) && (
            <p role="alert" className="text-sm text-minus">
              {tabLost
                ? t(review.copilot_tab_closed ? "validation.tab_lost_copilot" : "validation.tab_lost")
                : t("validation.fill_error", { error: serverMessage(review.fill_error, lookup) })}
            </p>
          )}
          {review.cv_warning && (
            <p role="alert" className="text-sm text-minus">{t("validation.cv_warning", { warning: serverMessage(review.cv_warning, lookup) })}</p>
          )}

          {/* Sent outside applAI: no review nor fields to show. */}
          {(review.problems !== null || review.state !== "sent") && (
          <section aria-labelledby="validation-problems" className="space-y-3">
            <h3 id="validation-problems" className="text-lg font-semibold">{t("validation.problems.title")}</h3>
            {review.problems && review.problems.length > 0 ? (
              <ul className="space-y-2">
                {review.problems.map((p, index) => (
                  <li
                    key={index}
                    className={`flex flex-wrap items-baseline gap-2 rounded-block border px-4 py-3 text-sm ${
                      p.severity === "blocking"
                        ? "border-minus-border bg-minus-bg text-minus"
                        : "border-unknown-border bg-unknown-bg text-unknown"
                    }`}
                  >
                    <span className="font-semibold">{t(`validation.severity.${p.severity}`)}</span>
                    <strong>{p.field}</strong>
                    <span className="[overflow-wrap:anywhere]">{serverMessage(p.message, lookup)}</span>
                  </li>
                ))}
              </ul>
            ) : review.problems !== null && (
              <p className="rounded-block border border-plus-border bg-plus-bg px-4 py-3 text-sm text-plus">
                {t("validation.problems.none")}
              </p>
            )}
          </section>
          )}

          {review.fields.some((f) => f.asked) && (
            <section aria-labelledby="validation-street" className="space-y-3">
              <h3 id="validation-street" className="text-lg font-semibold">{t("validation.street.title")}</h3>
              <p className="text-sm text-muted">{t("validation.street.asked_hint")}</p>
              {review.fields.filter((f) => f.asked).map((f) => (
                <StreetQuestion key={f.field} id={id} label={f.label} onSaved={() => api.formReview(id).then(setReview, () => {})} />
              ))}
            </section>
          )}

          {/* The form_filler's picks on the choice fields (fill_choices): none kept before it made them. */}
          {(asked.length > 0 || picked.length > 0 || blank.length > 0) && (
            <section aria-labelledby="validation-choices" className="space-y-3">
              <h3 id="validation-choices" className="text-lg font-semibold">{t("validation.choices.title")}</h3>
              {asked.length > 0 && <p className="text-sm text-muted">{t("validation.choices.asked_hint")}</p>}
              {asked.map((choice) => (
                <ChoiceQuestion
                  key={choice.field} id={id} choice={choice}
                  multiple={review.fields[choice.field]?.type === "checkbox"}
                  onSaved={() => api.formReview(id).then(setReview, () => {})}
                />
              ))}
              {picked.length > 0 && (
                <ul className="space-y-2">
                  {picked.map((choice) => (
                    <li key={choice.field} className="space-y-1 rounded-block bg-surface p-4 text-sm">
                      <strong className="block [overflow-wrap:anywhere]">{choice.label}</strong>
                      <p className="[overflow-wrap:anywhere]">{choice.options?.join(", ")}</p>
                      <p className="text-muted [overflow-wrap:anywhere]">{restsOn(choice)}</p>
                    </li>
                  ))}
                </ul>
              )}
              {blank.length > 0 && (
                <div className="space-y-2 rounded-block border border-unknown-border bg-unknown-bg px-4 py-3 text-sm text-unknown">
                  <h4 id="validation-choices-blank" className="font-semibold">{t("validation.choices.blank")}</h4>
                  <ul aria-labelledby="validation-choices-blank" className="list-disc pl-5">
                    {blank.map((choice) => <li key={choice.field} className="[overflow-wrap:anywhere]">{choice.label}</li>)}
                  </ul>
                  <p>{t("validation.choices.blank_hint")}</p>
                </div>
              )}
            </section>
          )}

          {review.send_read_error && (
            <p role="note" className="text-sm text-unknown">{serverMessage(review.send_read_error, lookup)}</p>
          )}

          {review.fields.length > 0 && (
          <section aria-labelledby="validation-fields" className="space-y-3">
            <h3 id="validation-fields" className="text-lg font-semibold">{t("validation.fields.title")}</h3>
            <ul className="space-y-3">
              {review.fields.map((field) => {
                const value = Array.isArray(field.value) ? field.value.join(", ") : field.value;
                return (
                  <li key={field.field} className="space-y-2 rounded-block bg-surface p-4">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <strong className="[overflow-wrap:anywhere]">{field.label}</strong>
                      {review.state === "reviewed" && (
                        <label className="flex cursor-pointer items-center gap-2 text-sm text-muted">
                          <input type="checkbox" checked={corrected.includes(field.field)} onChange={() => toggle(field.field)} />
                          <span>{t("validation.field.corrected")}</span>
                          <span className="sr-only">{field.label}</span>
                        </label>
                      )}
                    </div>
                    {field.type === "file" ? (
                      <div className="flex flex-wrap items-center gap-3 text-sm">
                        {field.file.length > 0 ? <span className="[overflow-wrap:anywhere]">{field.file.join(", ")}</span> : <span className="text-minus">{field.unfilled ?? t("validation.field.missing_file")}</span>}
                        {field.slots.map((slot) => (
                          <button
                            key={slot}
                            type="button"
                            onClick={(event) => {
                              eye.current = event.currentTarget;
                              // One file: its name; several share the field, named by its label.
                              setPreview({ slot, name: (field.slots.length === 1 && field.file[0]) || field.label });
                            }}
                            aria-label={t(`validation.field.see_${slot}`)} title={t(`validation.field.see_${slot}`)}
                            className={`${button} px-3`}
                          >
                            <EyeIcon />
                          </button>
                        ))}
                      </div>
                    ) : value ? (
                      <Paragraphs text={value} className="text-sm" />
                    ) : (
                      <p className="text-sm text-muted">{field.unfilled ?? t("validation.field.empty")}</p>
                    )}
                  </li>
                );
              })}
            </ul>
          </section>
          )}

          {review.has_screenshot && (
            <section aria-labelledby="validation-screenshot" className="space-y-3">
              <h3 id="validation-screenshot" className="text-lg font-semibold">{t("validation.screenshot.title")}</h3>
              <img src={`/api/applications/${id}/screenshot${shot ? `?v=${shot}` : ""}`} alt={t("validation.screenshot.alt")} className="w-full rounded-block border border-border" />
            </section>
          )}

          {preview && <PdfDialog id={id} slot={preview.slot} name={preview.name} onClose={closePreview} />}

          {actionFailed && <p role="alert" className="text-minus">{actionFailed}</p>}

          <div className="flex flex-wrap items-center gap-3">
            {/* The demo sends nothing (ADR 0003): the API refuses these anyway. */}
            {!demo && canAuthorize && (review.send_authorized ? (
              <button type="button" disabled className={button}>{t("validation.send_authorized")}</button>
            ) : !review.fill_again && (
              <button
                type="button" disabled={busy} className={button}
                onClick={() => {
                  const labels = review.fields.filter((f) => corrected.includes(f.field)).map((f) => f.label);
                  run(
                    () => api.validateAndAuthorize(id, review.state, labels),
                    () => setReview((old) => old && { ...old, state: "validated", send_authorized: true, send_error: null }),
                  );
                }}
              >
                {t("validation.all_good")}
              </button>
            ))}
            {!demo && review.state === "validated" && (
              <button type="button" disabled={busy} onClick={() => run(() => api.markSent(id), onDone)} className={button}>{t("validation.mark_sent")}</button>
            )}
            {canFillAgain && (
              <button
                type="button" disabled={busy || waiting} className={button}
                onClick={() => {
                  // In the click, for the extension to open its side panel (extension/wake.js).
                  window.postMessage({ type: "applai-panel" }, window.location.origin);
                  run(() => api.fillAgain(id), () => {
                    // The extension starts the fill now, not at its next alarm.
                    window.postMessage({ type: "applai-wake" }, window.location.origin);
                    setReview((old) => old && { ...old, fill_again: true, fill_error: null, send_authorized: false });
                  });
                }}
              >
                {t(waiting ? "validation.resume_asked" : "validation.resume")}
              </button>
            )}
            {canReopen && !confirmReopen && (
              <button type="button" disabled={busy} onClick={() => setConfirmReopen(true)} className={button}>{t("validation.reopen")}</button>
            )}
            {canDrop && !confirmDrop && (
              <button type="button" disabled={busy} onClick={() => setConfirmDrop(true)} className={button}>{t("validation.drop")}</button>
            )}
          </div>

          {canReopen && confirmReopen && (
            <div ref={intoView} className="flex flex-wrap items-center gap-3">
              <p className="basis-full">{t("validation.reopen_question")}</p>
              <button type="button" disabled={busy} onClick={() => run(() => api.reopenAnswers(id), onReopen)} className={button}>
                {t("validation.reopen_confirm")}
              </button>
              <button type="button" disabled={busy} onClick={() => setConfirmReopen(false)} className={button}>{t("correct.cancel")}</button>
            </div>
          )}

          {canDrop && confirmDrop && (
            <div ref={intoView} className="rounded-block border border-outline p-4">
              <DeclinePanel
                kind="drop"
                reasons={DROP_REASONS}
                initial={review.offer_closed ? ["offer_closed"] : undefined}
                onCancel={() => setConfirmDrop(false)}
                onSave={(reasons, note) => run(() => api.dropApplication(id, reasons, note || undefined), onDone)}
              />
            </div>
          )}
        </>
      )}
    </div>
  );
}
