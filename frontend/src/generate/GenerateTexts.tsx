import { useEffect, useState, type FormEvent } from "react";
import AnswerHighlights from "../shared/AnswerHighlights";
import { ApiError, api, type Answer, type Draft, type GenerateItem, type ReviewProblem } from "../api";
import CheckProblems from "./CheckProblems";
import { RewritePanel, useRewrite } from "../shared/Rewrite";
import { serverMessage } from "../shared/lib/server-message";
import { useSettings } from "../shared/lib/settings";
import { button } from "../shared/lib/styles";

type Kind = GenerateItem["kind"];

const shown = (answer: Answer) => answer.edited_text ?? answer.text;

/**
 * The letter and the questions of a by-hand application's page, under its CV: each is generated on
 * demand in the page's language and kept by the server. One run goes at a time, as the server allows
 * (a second one answers 409), so every button waits for it. The rewrite is Correct's: its remarks and
 * its general instruction, which alone rewrites every text. onLetter is told the letter's text as it
 * changes; letterProblems are the check's, shown beside the letter's PDF.
 */
export default function GenerateTexts({ applicationId, lang, onLetter, letterProblems = [] }: {
  applicationId: number;
  lang: "fr" | "en";
  onLetter?: (text: string | null) => void;
  letterProblems?: ReviewProblem[];
}) {
  const { t, lookup } = useSettings();
  const [draft, setDraft] = useState<Draft | null>(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const [running, setRunning] = useState<Kind | null>(null);
  const [errors, setErrors] = useState<Partial<Record<Kind, string>>>({});

  const rewrite = useRewrite(applicationId, setDraft);

  /** The draft a generation returned; the remarks on a text that changed or went no longer point at a passage. */
  function show(next: Draft) {
    const changed = (draft?.answers ?? [])
      .filter((old) => { const now = next.answers.find((a) => a.id === old.id); return !now || shown(now) !== shown(old); })
      .map((old) => old.id);
    rewrite.dropRemarks(changed);
    setDraft(next);
  }

  useEffect(() => {
    let current = true;
    api.draft(applicationId).then(
      (loaded) => current && setDraft(loaded),
      () => current && setLoadFailed(true),
    );
    return () => {
      current = false;
    };
  }, [applicationId]);

  /** Resolves true when the text was generated. */
  function generate(item: GenerateItem): Promise<boolean> {
    if (running || rewrite.rewriting) return Promise.resolve(false);
    setRunning(item.kind);
    setErrors((now) => ({ ...now, [item.kind]: undefined }));
    return api.generateText(applicationId, item).then(
      (next) => {
        show(next);
        setRunning(null);
        return true;
      },
      (failure: unknown) => {
        const detail = failure instanceof ApiError && typeof failure.detail === "string" ? serverMessage(failure.detail, lookup) : null;
        const known = detail !== null && detail !== (failure as ApiError).detail;
        setErrors((now) => ({ ...now, [item.kind]: known ? t("generate.failed_with", { error: detail }) : t("generate.failed") }));
        setRunning(null);
        return false;
      },
    );
  }

  const busy = running !== null || rewrite.rewriting;
  const answers = draft?.answers ?? [];
  const letter = answers.find((a) => a.kind === "cover_letter");
  const questions = answers.filter((a) => a.kind === "question");
  const letterText = letter ? shown(letter) : null;
  useEffect(() => onLetter?.(letterText), [onLetter, letterText]);

  function card(answer: Answer) {
    return (
      <TextCard
        key={shown(answer)} // a new text starts over: not copied yet
        answer={answer}
        pdf={answer.kind === "cover_letter" ? `/api/applications/${applicationId}/files/cover_letter` : null}
        problems={answer.kind === "cover_letter" ? letterProblems : []}
        remarks={rewrite.remarks.filter((r) => r.answer_id === answer.id)}
        disabled={busy}
        onAddRemark={rewrite.addRemark}
        onRemoveRemark={rewrite.removeRemark}
      />
    );
  }

  return (
    <>
      {loadFailed && <p role="alert" className="text-sm text-minus">{t("generate.load_error")}</p>}
      {answers.length > 0 && <RewritePanel rewrite={rewrite} blocked={running !== null} />}
      <section aria-labelledby="generate-letter" className="space-y-3">
        <h2 id="generate-letter" className="text-xl font-semibold">{t("generate.letter")}</h2>
        <button
          type="button"
          disabled={busy}
          aria-busy={running === "cover_letter"}
          onClick={() => void generate({ kind: "cover_letter", language: lang })}
          className={button}
        >
          {running === "cover_letter" ? t("generate.generating") : t("generate.generate")}
        </button>
        {errors.cover_letter && <p role="alert" className="text-sm text-minus">{errors.cover_letter}</p>}
        {letter && card(letter)}
      </section>
      <section aria-labelledby="generate-questions" className="space-y-3">
        <h2 id="generate-questions" className="text-xl font-semibold">{t("generate.questions")}</h2>
        <QuestionForm
          lang={lang}
          busy={busy}
          running={running === "question"}
          onGenerate={generate}
        />
        {errors.question && <p role="alert" className="text-sm text-minus">{errors.question}</p>}
        <ul className="space-y-4">
          {questions.map((answer) => <li key={answer.id}>{card(answer)}</li>)}
        </ul>
      </section>
    </>
  );
}

/** The question field with its optional limit: they are emptied once the answer is there, kept when the run fails. */
function QuestionForm({ lang, busy, running, onGenerate }: {
  lang: "fr" | "en";
  busy: boolean;
  running: boolean;
  onGenerate: (item: GenerateItem) => Promise<boolean>;
}) {
  const { t } = useSettings();
  const [label, setLabel] = useState("");
  const [limit, setLimit] = useState("");
  const field = "min-h-11 w-full rounded-block border border-outline bg-raised px-4 py-2";

  function submit(event: FormEvent) {
    event.preventDefault();
    const question = label.trim();
    if (busy || !question) return;
    const max = Number(limit);
    const item: GenerateItem = { kind: "question", language: lang, label: question, ...(limit && max >= 1 ? { max_chars: max } : {}) };
    void onGenerate(item).then((done) => {
      if (done) {
        setLabel("");
        setLimit("");
      }
    });
  }

  return (
    <form onSubmit={submit} className="space-y-3">
      <label className="block space-y-1">
        <span className="text-sm text-muted">{t("generate.question")}</span>
        <input required maxLength={2000} value={label} onChange={(event) => setLabel(event.target.value)} className={field} />
      </label>
      <label className="block max-w-xs space-y-1">
        <span className="text-sm text-muted">{t("generate.limit")}</span>
        <input type="number" min={1} max={20000} value={limit} onChange={(event) => setLimit(event.target.value)} className={field} />
      </label>
      <button type="submit" disabled={busy || !label.trim()} aria-busy={running} className={button}>
        {running ? t("generate.generating") : t("generate.generate")}
      </button>
    </form>
  );
}

/** One generated text: its question (not the letter's), the judge's warnings, its text to select from, « Copier », and the letter's PDF with the check's problems. */
function TextCard({ answer, pdf, problems, remarks, disabled, onAddRemark, onRemoveRemark }: {
  answer: Answer;
  pdf: string | null;
  problems: ReviewProblem[];
  remarks: Parameters<typeof AnswerHighlights>[0]["remarks"];
  disabled: boolean;
  onAddRemark: Parameters<typeof AnswerHighlights>[0]["onAddRemark"];
  onRemoveRemark: Parameters<typeof AnswerHighlights>[0]["onRemoveRemark"];
}) {
  const { t, lookup } = useSettings();
  const [copied, setCopied] = useState(false);
  const text = shown(answer);

  return (
    <article aria-label={answer.label} className="space-y-3 rounded-block bg-surface p-4">
      {pdf === null && <h3 className="font-semibold [overflow-wrap:anywhere]">{answer.label}</h3>}
      {answer.warnings.map((warning) => (
        <p key={warning} role="note" className="rounded-block border border-minus px-3 py-2 text-sm text-minus">
          {t("correct.warning", { warning: serverMessage(warning, lookup) })}
        </p>
      ))}
      <AnswerHighlights
        answerId={answer.id}
        answerLabel={answer.label}
        text={text}
        remarks={remarks}
        disabled={disabled}
        onAddRemark={onAddRemark}
        onRemoveRemark={onRemoveRemark}
      />
      <div className="flex flex-wrap gap-3">
        {/* A refused clipboard leaves the button as it was: nothing says copied. */}
        <button
          type="button"
          onClick={() => navigator.clipboard.writeText(text).then(() => setCopied(true), () => {})}
          className={button}
        >
          {t(copied ? "validation.sent.copied" : "validation.sent.copy")}
        </button>
        {pdf !== null && (
          <a href={pdf} target="_blank" rel="noreferrer" className={button}>
            {t("generate.pdf")}
          </a>
        )}
      </div>
      <CheckProblems problems={problems} />
    </article>
  );
}
