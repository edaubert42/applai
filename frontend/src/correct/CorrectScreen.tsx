import { useEffect, useState } from "react";
import AnswerHighlights, { type LocalRemark } from "../shared/AnswerHighlights";
import { api, ApiError, type Answer, type CitedFact, type Draft, type Row } from "../api";
import CvBlock from "./CvBlock";
import { RewritePanel, useRewrite } from "../shared/Rewrite";
import { serverMessage } from "../shared/lib/server-message";
import { useSettings } from "../shared/lib/settings";
import { button } from "../shared/lib/styles";

const RESOLVED = ["accepted", "edited", "cleared"];
const TAILORING_POLL_MS = 3000;

/**
 * The Correct screen: the drafted answers of one application, to accept, edit or reject one
 * by one, or to write when no fact answered them (missing), then the answers gate. Nothing
 * here fills or sends the form.
 */
export default function CorrectScreen({
  row,
  onBack,
  onDone,
}: {
  row: Row;
  onBack: () => void;
  /** The answers gate is closed: back to the dashboard, which loads the new state. */
  onDone: () => void;
}) {
  const { t } = useSettings();
  const id = row.id;
  const [draft, setDraft] = useState<Draft | null>(null);
  const [failed, setFailed] = useState(id === null);
  const [refused, setRefused] = useState<"failed" | "taken_over" | null>(null);
  const [validating, setValidating] = useState(false);
  // A call's draft does not say cv_tailoring: what the last read said stays.
  const update = (next: Draft) => setDraft((old) => ({ ...old, ...next }));
  const rewrite = useRewrite(id, update);
  const { remarks, rewriting } = rewrite;
  const tailoring = draft?.cv_tailoring === true;

  useEffect(() => {
    if (id === null) return;
    let current = true;
    api.draft(id).then(
      (loaded) => current && setDraft(loaded),
      () => current && setFailed(true),
    );
    return () => {
      current = false;
    };
  }, [id]);

  // Any change to the draft restarts this and drops the read in flight, which may predate it.
  useEffect(() => {
    if (id === null || !draft?.cv_tailoring) return;
    let current = true;
    const timer = setInterval(() => {
      api.draft(id).then(
        (loaded) => {
          if (!current) return;
          setFailed(false);
          // A decision may be queued but not yet rendered, so the cleanup has not run.
          setDraft((old) => (old === draft ? loaded : old));
        },
        () => current && setFailed(true),
      );
    }, TAILORING_POLL_MS);
    return () => {
      current = false;
      clearInterval(timer);
    };
  }, [id, draft]);

  /** An answer, as the API returned it after a decision: the others are left as they are. */
  function replace(answer: Answer) {
    setRefused(null);
    const previous = draft?.answers.find((a) => a.id === answer.id);
    const oldText = previous ? (previous.edited_text ?? previous.text) : null;
    const newText = answer.edited_text ?? answer.text;
    if (oldText !== newText) rewrite.dropRemarks([answer.id]);
    setDraft((old) => old && { ...old, answers: old.answers.map((a) => (a.id === answer.id ? answer : a)) });
  }

  function validate() {
    if (id === null || validating || rewriting) return;
    setRefused(null);
    setValidating(true);
    // In the click, for the extension to open its side panel (extension/wake.js).
    window.postMessage({ type: "applai-panel" }, window.location.origin);
    api.answersChecked(id).then(
      () => {
        window.postMessage({ type: "applai-wake" }, window.location.origin); // the fill starts now
        onDone();
      },
      (error: unknown) => {
        setValidating(false);
        setRefused(error instanceof ApiError && error.detail === "taken_over" ? "taken_over" : "failed");
      },
    );
  }

  const ready =
    draft !== null &&
    draft.answers.every((a) => RESOLVED.includes(a.status)) &&
    draft.cv_changes.every((c) => c.status !== "pending");

  return (
    <div className="mx-auto max-w-215 space-y-6">
      <button type="button" onClick={onBack} className={button}>
        {t("correct.back")}
      </button>
      {failed && <p role="alert" className="text-minus">{t("correct.error")}</p>}
      {draft && id !== null && (
        <>
          <header className="space-y-1">
            <h2 className="text-xl font-semibold [overflow-wrap:anywhere]">{draft.title}</h2>
            <p className="text-muted [overflow-wrap:anywhere]">{draft.company}</p>
            <a href={row.url} target="_blank" rel="noreferrer" className={`${button} mt-2`}>
              {t("applications.offer")}
            </a>
          </header>
          {draft.draft_error && (
            <p className="text-sm text-minus">{t("correct.draft_error", { error: draft.draft_error })}</p>
          )}
          {tailoring && <p role="status" className="text-muted">{t("correct.tailoring")}</p>}
          {draft.answers.length === 0 ? (
            <p className="text-muted">{t("correct.none")}</p>
          ) : (
            <>
              <RewritePanel rewrite={rewrite} />
              <ul className="space-y-4">
                {draft.answers.map((answer) => (
                  <li key={answer.id}>
                    <AnswerCard
                      applicationId={id}
                      answer={answer}
                      remarks={remarks.filter((r) => r.answer_id === answer.id)}
                      rewriting={rewriting}
                      onAddRemark={rewrite.addRemark}
                      onRemoveRemark={rewrite.removeRemark}
                      onChange={replace}
                    />
                  </li>
                ))}
              </ul>
            </>
          )}
          {(draft.cv_photo !== null || draft.cv_warning !== null) && <CvBlock draft={draft} onDraft={update} />}
          {refused && <p role="alert" className="text-minus">{t(`correct.validate_${refused}`)}</p>}
          {!tailoring && (
            <button type="button" disabled={!ready || validating || rewriting} onClick={validate} className={button}>
              {t("correct.validate")}
            </button>
          )}
        </>
      )}
    </div>
  );
}

type Mode = "view" | "edit" | "reject";

function AnswerCard({
  applicationId,
  answer,
  remarks,
  rewriting,
  onAddRemark,
  onRemoveRemark,
  onChange,
}: {
  applicationId: number;
  answer: Answer;
  remarks: LocalRemark[];
  rewriting: boolean;
  onAddRemark: (remark: Omit<LocalRemark, "id">) => void;
  onRemoveRemark: (id: number) => void;
  onChange: (answer: Answer) => void;
}) {
  const { t, lookup } = useSettings();
  const [mode, setMode] = useState<Mode>("view");
  const [text, setText] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [shortening, setShortening] = useState(false);
  const [failed, setFailed] = useState(false);
  const shown = answer.edited_text ?? answer.text;
  const blank = answer.status === "missing" || answer.status === "cleared"; // no text: the candidate writes it
  const titleId = `answer-${answer.id}`;

  function open(next: Mode) {
    setMode(next);
    setFailed(false);
    setReason("");
    setText(shown);
  }

  function send(decision: Parameters<typeof api.decideAnswer>[2]) {
    setBusy(true);
    setFailed(false);
    api.decideAnswer(applicationId, answer.id, decision).then(
      (decided) => {
        setBusy(false);
        setMode("view");
        onChange(decided);
      },
      () => {
        setBusy(false);
        setFailed(true);
      },
    );
  }

  function shorten() {
    setBusy(true);
    setShortening(true);
    setFailed(false);
    api.shortCoverLetter(applicationId, answer.id).then(
      (shortened) => {
        setBusy(false);
        setShortening(false);
        onChange(shortened);
      },
      () => {
        setBusy(false);
        setShortening(false);
        setFailed(true);
      },
    );
  }

  function switchFormal(formal: boolean) {
    setBusy(true);
    setFailed(false);
    api.setLetterFormal(applicationId, answer.id, formal).then(
      (switched) => {
        setBusy(false);
        onChange(switched);
      },
      () => {
        setBusy(false);
        setFailed(true);
      },
    );
  }

  const note = reason.trim();
  const field = "min-h-11 w-full rounded-block border border-outline bg-raised px-4 py-2";
  const pill = "rounded-pill bg-raised px-3 py-1 text-sm";

  return (
    <article aria-labelledby={titleId} className="space-y-3 rounded-block bg-surface p-4">
      <div className="flex flex-wrap items-center gap-3">
        <h3 id={titleId} className="min-w-0 flex-1 basis-60 font-semibold [overflow-wrap:anywhere]">
          {answer.label}
        </h3>
        {answer.base_answer !== null && <span className={pill}>{t("correct.base_answer")}</span>}
        <span className={pill}>{t(`correct.status.${answer.status}`)}</span>
      </div>
      {answer.warnings.map((warning) => (
        <p key={warning} role="note" className="rounded-block border border-minus px-3 py-2 text-sm text-minus">
          {t("correct.warning", { warning: serverMessage(warning, lookup) })}
        </p>
      ))}
      {blank && (
        <form
          onSubmit={(event) => {
            event.preventDefault();
            send({ decision: "edit", text });
          }}
          className="space-y-3"
        >
          {answer.missing !== null && (
            <p role="note" className="text-sm [overflow-wrap:anywhere]">
              {t("correct.missing", { missing: answer.missing })}
            </p>
          )}
          <label className="block space-y-1">
            <span className="text-sm text-muted">{t("correct.missing_text")}</span>
            <textarea value={text} rows={4} onChange={(event) => setText(event.target.value)} className={field} />
          </label>
          <div className="flex flex-wrap gap-3">
            <button type="submit" disabled={busy || rewriting || !text.trim()} className={button}>
              {t("correct.save")}
            </button>
            {answer.optional && answer.status === "missing" && (
              <button
                type="button"
                disabled={busy || rewriting}
                onClick={() => send({ decision: "clear" })}
                className={button}
              >
                {t("correct.clear")}
              </button>
            )}
          </div>
        </form>
      )}
      {!blank && (
        <AnswerHighlights
          answerId={answer.id}
          answerLabel={answer.label}
          text={shown}
          remarks={remarks}
          disabled={busy || rewriting || mode !== "view"}
          onAddRemark={onAddRemark}
          onRemoveRemark={onRemoveRemark}
        />
      )}
      <Facts sentences={answer.sentences} />

      {mode === "view" && !blank && (
        <div className="flex flex-wrap gap-3">
          {answer.status !== "accepted" && answer.status !== "edited" && (
            <button
              type="button"
              disabled={busy || rewriting || answer.status === "rejected"}
              onClick={() => send({ decision: "accept" })}
              className={button}
            >
              {t("correct.accept")}
            </button>
          )}
          <button type="button" disabled={busy || rewriting} onClick={() => open("edit")} className={button}>
            {t("correct.edit")}
          </button>
          <button type="button" disabled={busy || rewriting} onClick={() => open("reject")} className={button}>
            {t("correct.reject")}
          </button>
          {answer.kind === "cover_letter" && (
            <button type="button" disabled={busy || rewriting} onClick={shorten} className={button}>
              {shortening ? t("correct.rewriting") : t("correct.short")}
            </button>
          )}
          {answer.kind === "cover_letter" && (
            <label className="flex min-h-11 items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={answer.formal}
                disabled={busy || rewriting}
                onChange={(event) => switchFormal(event.target.checked)}
                className="size-4 accent-primary"
              />
              {t("correct.formal")}
            </label>
          )}
        </div>
      )}

      {mode === "edit" && (
        <form
          onSubmit={(event) => {
            event.preventDefault();
            send(note ? { decision: "edit", text, reason: note } : { decision: "edit", text });
          }}
          className="space-y-3"
        >
          <label className="block space-y-1">
            <span className="text-sm text-muted">{t("correct.edit_text")}</span>
            <textarea value={text} rows={6} onChange={(event) => setText(event.target.value)} className={field} />
          </label>
          <label className="block space-y-1">
            <span className="text-sm text-muted">{t("correct.reason")}</span>
            <input value={reason} onChange={(event) => setReason(event.target.value)} className={field} />
          </label>
          <div className="flex flex-wrap gap-3">
            <button type="submit" disabled={busy || !text.trim()} className={button}>
              {t("correct.save")}
            </button>
            <button type="button" disabled={busy} onClick={() => setMode("view")} className={button}>
              {t("correct.cancel")}
            </button>
          </div>
        </form>
      )}

      {mode === "reject" && (
        <form
          onSubmit={(event) => {
            event.preventDefault();
            send({ decision: "reject", reason: note });
          }}
          className="space-y-3"
        >
          <label className="block space-y-1">
            <span className="text-sm text-muted">{t("correct.reject_reason")}</span>
            <input value={reason} onChange={(event) => setReason(event.target.value)} className={field} />
          </label>
          <div className="flex flex-wrap gap-3">
            <button type="submit" disabled={busy || !note} className={button}>
              {busy ? t("correct.regenerating") : t("correct.regenerate")}
            </button>
            <button type="button" disabled={busy} onClick={() => setMode("view")} className={button}>
              {t("correct.cancel")}
            </button>
          </div>
        </form>
      )}
      {failed && <p role="alert" className="text-sm text-minus">{t("correct.decision_failed")}</p>}
    </article>
  );
}

/**
 * The facts the answer's sentences cite, each once, with its ID and its text: the company's, each
 * with a link to its page, in view for the candidate to check, then the candidate's own, folded.
 */
function Facts({ sentences }: { sentences: Answer["sentences"] }) {
  const { t } = useSettings();
  const facts = new Map<string, CitedFact>();
  for (const sentence of sentences) for (const fact of sentence.facts) facts.set(fact.id, fact);
  const company = [...facts.values()].filter((fact) => fact.id.startsWith("C"));
  const own = [...facts.values()].filter((fact) => !fact.id.startsWith("C"));
  return (
    <>
      {company.length > 0 && (
        <section aria-label={t("correct.company_facts")} className="text-sm">
          <h4 className="text-muted">{t("correct.company_facts")}</h4>
          <FactList facts={company} missing={t("correct.company_fact_missing")} />
        </section>
      )}
      {own.length > 0 && (
        <details className="text-sm">
          <summary className="cursor-pointer text-muted">{t("correct.facts")}</summary>
          <FactList facts={own} missing={t("correct.fact_missing")} />
        </details>
      )}
    </>
  );
}

function FactList({ facts, missing }: { facts: CitedFact[]; missing: string }) {
  return (
    <ul className="mt-2 space-y-1">
      {facts.map((fact) => (
        <li key={fact.id} className="flex gap-2">
          <strong>{fact.id}</strong>
          <span className="[overflow-wrap:anywhere]">
            {fact.text ?? missing}
            {fact.url && (
              <>
                {" "}
                <a href={fact.url} target="_blank" rel="noreferrer" className="text-link underline hover:opacity-80">
                  {fact.url}
                </a>
              </>
            )}
          </span>
        </li>
      ))}
    </ul>
  );
}
